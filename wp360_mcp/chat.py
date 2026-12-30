"""A simple chat page, for people who have a Groq key but no assistant that supports MCP.

Nothing is stored: the conversation lives in the open page, and the sign-in in an encrypted cookie.
"""

import html
import json
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .api import ApiError, Session
from .auth import REFRESH_SECONDS, SIGN_IN_SECONDS, Wp360OAuth
from .config import Settings
from .groq import Groq, GroqError

COOKIE = "__Host-wp360"
STATE_COOKIE = "__Host-wp360-state"
MAX_MESSAGES = 9  # the question and the four exchanges before it
MAX_QUESTION = 2000
MAX_BODY = 100_000

_STYLE = """*{box-sizing:border-box}
body{margin:0;height:100dvh;display:flex;flex-direction:column;background:#f8fafc;color:#0f172a;
font:16px/1.5 system-ui,sans-serif}
header{display:flex;justify-content:space-between;align-items:center;padding:10px 16px;background:#fff;
border-bottom:1px solid #e2e8f0}h1{font-size:17px;margin:0}
main{flex:1;overflow-y:auto;padding:16px}main>*{max-width:760px;margin:0 auto 12px}
.msg{white-space:pre-wrap;overflow-wrap:anywhere;padding:10px 14px;border-radius:12px;background:#fff;
border:1px solid #e2e8f0}.me{background:#e0e7ff;border-color:#c7d2fe}
.error{background:#fef2f2;border-color:#fecaca;color:#b91c1c}.note{color:#475569;font-size:14px}
form.ask{display:flex;gap:8px;padding:12px 16px;background:#fff;border-top:1px solid #e2e8f0;justify-content:center}
textarea{flex:1;max-width:670px;height:48px;padding:10px;border:1px solid #94a3b8;border-radius:8px;font:inherit;
resize:none}
button{padding:10px 16px;border:0;border-radius:8px;background:#4f46e5;color:#fff;font:inherit;font-weight:600;
cursor:pointer}button:disabled{opacity:.6;cursor:default}
button.quiet{background:#fff;color:#334155;border:1px solid #cbd5e1;font-weight:400;padding:6px 12px}
.ideas{display:flex;flex-wrap:wrap;gap:8px}
textarea:focus-visible,button:focus-visible{outline:3px solid #a5b4fc;outline-offset:1px}"""

_CHAT = """<header><h1>WorkProvider360 chat</h1>
<form method="post" action="/chat/sign-out"><button class="quiet">Sign out</button></form></header>
<main id="log" aria-live="polite"><p class="note">Ask about the staff, clients, visits, hours and billing that you
can see in WorkProvider360. Nothing can be changed here. Your questions and the data needed for the answer are sent to
Groq. Answers can be wrong: check important things in WorkProvider360.</p>
<div class="ideas" id="ideas"><button class="quiet">Which shifts have no caregiver in the next 7 days?</button>
<button class="quiet">Who missed a clock-in yesterday?</button>
<button class="quiet">Which authorizations expire soon?</button></div></main>
<form class="ask" id="ask"><textarea id="q" aria-label="Your question" placeholder="Your question" maxlength="2000"
required autofocus></textarea><button id="send">Send</button></form>"""

_SCRIPT = """const $=id=>document.getElementById(id),log=$('log'),q=$('q'),send=$('send');let history=[];
function add(text,kind){const p=document.createElement('div');p.className='msg '+kind;p.textContent=text;
log.append(p);p.scrollIntoView({block:'end'});return p}
async function ask(text){text=text.trim();if(!text||send.disabled)return;
$('ideas')?.remove();add(text,'me');q.value='';send.disabled=true;const wait=add('Looking it up…','');
const d=new Date(),today=new Date(d-d.getTimezoneOffset()*60000).toISOString().slice(0,10);
const next=[...history,{role:'user',content:text}].slice(-9);
try{const r=await fetch('/chat/ask',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({messages:next,today})});
if(r.status===401){location.href='/';return}
const a=await r.json();wait.remove();
if(r.ok){add(a.answer,'');history=[...next,{role:'assistant',content:a.answer}]}
else{add(a.error,'error');q.value=text}}
catch{wait.remove();add('No connection. Try again.','error');q.value=text}
finally{send.disabled=false;q.focus()}}
$('ask').addEventListener('submit',e=>{e.preventDefault();ask(q.value)});
q.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();ask(q.value)}});
$('ideas').addEventListener('click',e=>{if(e.target.tagName==='BUTTON')ask(e.target.textContent)});"""


class ChatPage:
    def __init__(self, settings: Settings, oauth: Wp360OAuth, groq: Groq):
        self._settings = settings
        self._oauth = oauth
        self._groq = groq
        parts = urlsplit(settings.public_url)
        self._origin = f"{parts.scheme}://{parts.netloc}"

    async def show(self, request: Request) -> Response:
        missing = [
            name
            for name, value in (
                ("GROQ_API_KEY", self._settings.groq_api_key),
                ("CHAT_AGENCY_IDS", self._settings.chat_agencies),
            )
            if not value
        ]
        if missing:
            return _message(
                "The chat is not switched on",
                f"Add {' and '.join(missing)} in the settings of the server. AI assistants can connect at /mcp.",
            )
        try:
            session = await self._oauth.open_chat(request.cookies.get(COOKIE, ""))
        except ApiError as e:
            if e.is_outage:
                return _message("WorkProvider360 cannot be reached", "Try again in a moment.", 503)
            session = None
        if session is None:
            state = secrets.token_urlsafe(24)
            answer = RedirectResponse(self._oauth.chat_login_url(state), 303, {"Cache-Control": "no-store"})
            _set_cookie(answer, STATE_COOKIE, state, SIGN_IN_SECONDS)
            return answer
        if session.agency_id not in self._settings.chat_agencies:
            answer = _message(
                "The chat is not switched on for your agency",
                f"Your Agency ID is {session.agency_id}. Add it to CHAT_AGENCY_IDS in the settings of the server.",
                403,
            )
            answer.delete_cookie(COOKIE, secure=True)
            return answer
        answer = _page(_CHAT, _SCRIPT)
        self._keep(answer, session)
        return answer

    async def signed_in(self, request: Request) -> Response:
        """Back from the login page. The state cookie proves that this browser started the sign-in."""
        state = request.cookies.get(STATE_COOKIE, "")
        same = state and secrets.compare_digest(state.encode(), request.query_params.get("state", "").encode())
        session = self._oauth.redeem_chat_code(request.query_params.get("code", "")) if same else None
        answer = RedirectResponse("/", 303, {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        answer.delete_cookie(STATE_COOKIE, secure=True)
        if session:
            self._keep(answer, session)
        return answer

    async def ask(self, request: Request) -> Response:
        if not self._from_our_page(request):
            return _error("Open the chat page again.", 403)
        if not self._settings.groq_api_key:
            return _error("The chat is not switched on.", 404)
        try:
            session = await self._oauth.open_chat(request.cookies.get(COOKIE, ""))
        except ApiError as e:
            return _error(e.message, 503 if e.is_outage else 401)
        if session is None or session.agency_id not in self._settings.chat_agencies:
            return _error("Sign in again.", 401)
        question = await _read(request)
        if question is None:
            return _error("The question is empty or too long.", 400)
        try:
            answer = JSONResponse(
                {"answer": await self._groq.answer(self._oauth.chat_token(session), *question)},
                headers={"Cache-Control": "no-store"},
            )
        except GroqError as e:
            answer = _error(str(e), 424)  # not 502: a hosting proxy may replace that with its own page
        self._keep(answer, session)  # also after an error: the session may have been renewed
        return answer

    async def sign_out(self, request: Request) -> Response:
        if not self._from_our_page(request):
            return _error("Open the chat page again.", 403)
        answer = _message("You are signed out", "You can close this page.")
        answer.delete_cookie(COOKIE, secure=True)
        return answer

    def _from_our_page(self, request: Request) -> bool:
        return request.headers.get("origin") == self._origin

    def _keep(self, answer: Response, session: Session) -> None:
        _set_cookie(answer, COOKIE, self._oauth.seal_chat(session), REFRESH_SECONDS)


async def _read(request: Request) -> tuple[list[dict[str, str]], date] | None:
    """The conversation and the user's own date. The page sends both, so nothing in it is trusted."""
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY:
            return None
    try:
        data: Any = json.loads(body)
        messages = [{"role": m["role"], "content": m["content"]} for m in data["messages"]][-MAX_MESSAGES:]
        today = date.fromisoformat(data["today"])
    except (ValueError, KeyError, TypeError):
        return None
    if not all(m["role"] in ("user", "assistant") and isinstance(m["content"], str) for m in messages):
        return None
    if not messages or messages[-1]["role"] != "user" or not 0 < len(messages[-1]["content"].strip()) <= MAX_QUESTION:
        return None
    now = datetime.now(timezone.utc).date()
    if abs(today - now) > timedelta(days=1):  # a wrong clock on the PC
        today = now
    return [{**m, "content": m["content"][:MAX_QUESTION]} for m in messages], today


def _set_cookie(answer: Response, name: str, value: str, seconds: int) -> None:
    answer.set_cookie(name, value, max_age=seconds, secure=True, httponly=True, samesite="lax")


def _error(text: str, status: int) -> JSONResponse:
    return JSONResponse({"error": text}, status, {"Cache-Control": "no-store"})


def _message(title: str, text: str, status: int = 200) -> HTMLResponse:
    body = f'<main><h1>{html.escape(title)}</h1><p>{html.escape(text)}</p><p><a href="/">Open the chat</a></p></main>'
    return _page(body, status=status)


def _page(body: str, script: str = "", status: int = 200) -> HTMLResponse:
    nonce = secrets.token_urlsafe(16)
    policy = (
        f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; connect-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    code = f'<script nonce="{nonce}">{script}</script>' if script else ""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>WorkProvider360 chat</title>'
        f"<style>{_STYLE}</style></head><body>{body}{code}</body></html>",
        status,
        {
            "Cache-Control": "no-store",
            "Referrer-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": policy,
        },
    )
