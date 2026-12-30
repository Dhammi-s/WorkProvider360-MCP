"""The page on / that shows if everything runs, and the request log line by line. The browser asks for LOGS_PASSWORD."""

import base64
import binascii
import hmac
import secrets
from datetime import UTC, datetime
from html import escape
from typing import Any
from urllib.parse import urlencode, urljoin

import anyio.to_thread
import httpx2
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, Response

from . import __version__
from .config import Settings
from .log import LogStore, here, note_failure

_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}

_STYLE = """
:root{color-scheme:light dark}
body{font:14px/1.45 system-ui,sans-serif;margin:1.5rem;max-width:1500px}
h1{font-size:1.3rem;margin:0 0 .8rem}
.state{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:0 0 1rem}
.state dt{font-weight:600}.state dd{margin:0}
form{display:flex;gap:.8rem;flex-wrap:wrap;align-items:center;margin:0 0 1rem}
input[type=number]{width:6rem}input,button{font:inherit;padding:.2rem .4rem}
.wide{overflow-x:auto}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;vertical-align:top;padding:.3rem .5rem;border-bottom:1px solid #8884}
th,.no-wrap{white-space:nowrap}
tr.request td{border-top:2px solid #888;font-weight:600}
tr:not(.request) td.step{padding-left:1.6rem}
.target,.error{overflow-wrap:anywhere;min-width:14rem}
.ok{color:#18794e}.bad{color:#c62a2f}
@media(prefers-color-scheme:dark){.ok{color:#4cc38a}.bad{color:#ff8b8b}}
small{font-weight:400;opacity:.8}
details{font-weight:400}summary{cursor:pointer}
pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:22rem;overflow:auto;margin:.3rem 0;padding:.5rem;background:#8882}
"""

# Shows the times on the clock of the person who reads the page.
_SCRIPT = """
for (const t of document.querySelectorAll("time")) t.textContent = new Date(t.dateTime).toLocaleString();
"""


class LogPage:
    def __init__(self, settings: Settings, store: LogStore, transport: httpx2.AsyncBaseTransport | None = None):
        self._settings = settings
        self._store = store
        self._started = datetime.now(UTC)
        self._http = httpx2.AsyncClient(timeout=6, transport=transport, follow_redirects=False)

    async def show(self, request: Request) -> Response:
        if not self._signed_in(request):
            note_failure("LOGS_PASSWORD was not given or is wrong. A browser always asks once without it.", here())
            ask = {"WWW-Authenticate": 'Basic realm="WorkProvider360 MCP logs", charset="UTF-8"', **_HEADERS}
            return PlainTextResponse("Give any user name, and LOGS_PASSWORD as the password.", 401, ask)

        agency, user, before = (_number(request, name) for name in ("agency", "user", "before"))
        only_failed = request.query_params.get("failed") == "1"
        try:
            lines = await anyio.to_thread.run_sync(self._store.read, agency, user, only_failed, before)
            source = "the monitoring database"
            problem = self._store.problem
        except Exception as e:  # show what there is; the reason is on the page
            lines = self._store.read_recent(agency, user, only_failed)
            source = "the memory of this server (only since the last start)"
            problem = self._store.problem
            if self._store.enabled and not problem:
                problem = f"Reading the monitoring database fails: {self._store.explain(e)}"

        saving = "Saving" if self._store.enabled else "Saving is switched off (ISLOGENABLED is not 1)"
        states = [
            ("This MCP server", True, f"Running, version {__version__}, since {_time(self._started)}"),
            ("WorkProvider360 API", *await self._api_state()),
            ("Groq key", bool(self._settings.groq_api_key), "Set" if self._settings.groq_api_key else "GROQ_API_KEY is not set"),
            ("Monitoring database", not problem, escape(problem or saving)),
        ]  # fmt: skip
        nonce = secrets.token_urlsafe(16)
        page = _page(states, lines, source, {"agency": agency, "user": user, "failed": int(only_failed) or None}, nonce)
        policy = (
            f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'"
        )
        return HTMLResponse(page, headers={"Content-Security-Policy": policy, **_HEADERS})

    def _signed_in(self, request: Request) -> bool:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        try:
            _, _, password = base64.b64decode(value, validate=True).partition(b":")
        except (binascii.Error, ValueError):
            return False
        return scheme.lower() == "basic" and hmac.compare_digest(password, self._settings.logs_password.encode())

    async def _api_state(self) -> tuple[bool, str]:
        address = urljoin(self._settings.api_url, "/health/monitoring")
        try:
            answer = await self._http.get(address)
        except httpx2.HTTPError as e:
            return False, f"Not reachable: {escape(type(e).__name__)} ({escape(address)})"
        words = f"HTTP {answer.status_code} {escape(answer.text[:60])} ({escape(address)})"
        return answer.is_success, f"{'Running' if answer.is_success else 'Answers with a problem'}: {words}"


def _number(request: Request, name: str) -> int | None:
    text = request.query_params.get(name, "")
    return int(text) if text.isascii() and text.isdigit() and len(text) < 10 else None


def _page(
    states: list[tuple[str, bool, str]], lines: list[dict[str, Any]], source: str, chosen: dict[str, Any], nonce: str
) -> str:
    state = "".join(f'<dt>{n}</dt><dd class="{"ok" if ok else "bad"}">{text}</dd>' for n, ok, text in states)
    rows = "".join(_row(line) for line in lines) or '<tr><td colspan="9">No lines.</td></tr>'
    requests = [line["LogId"] for line in lines if line["Step"] == "Request" and line.get("LogId")]
    older = ""
    if len(requests) >= 50:
        query = urlencode({**{k: v for k, v in chosen.items() if v is not None}, "before": requests[-1]})
        older = f'<p><a href="/?{escape(query)}">Older requests</a></p>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>WorkProvider360 MCP logs</title><style nonce="{nonce}">{_STYLE}</style></head><body>
<h1>WorkProvider360 MCP logs</h1>
<dl class="state">{state}</dl>
<form method="get" action="/">
<label>Agency ID <input type="number" name="agency" min="1" value="{chosen["agency"] or ""}"></label>
<label>User ID <input type="number" name="user" min="1" value="{chosen["user"] or ""}"></label>
<label><input type="checkbox" name="failed" value="1"{" checked" if chosen["failed"] else ""}> Only failures</label>
<button>Show</button> <a href="/">Show all</a>
</form>
<p>Newest request first, with its steps under it. Lines come from {source}.</p>
<div class="wide"><table><thead><tr><th>Time</th><th>Step</th><th>Address or tool</th><th>Agency</th><th>User</th>
<th>Came from</th><th>Result</th><th>Failure and line of code</th><th>Input / output</th></tr></thead>
<tbody>{rows}</tbody></table></div>{older}
<script nonce="{nonce}">{_SCRIPT}</script></body></html>"""


def _row(line: dict[str, Any]) -> str:
    def text(name: str) -> str:
        value = line.get(name)
        return "" if value is None else escape(str(value))

    first = line["Step"] == "Request"
    ok = bool(line["Success"])
    error = text("Error") + (f"<br><code>{text('ErrorLocation')}</code>" if line.get("ErrorLocation") else "")
    data = "".join(
        f"<details><summary>{name}</summary><pre>{text(name)}</pre></details>" for name in ("Input", "Output") if line.get(name)
    )
    came_from = f"{text('CallerIp')}<br><small>{text('CallerAgent') or 'no name given'}</small>" if first else ""
    return (
        f'<tr{" class=request" if first else ""}><td class="no-wrap">{_time(line["EventTime"])}</td>'
        f'<td class="step">{text("Step")}</td><td class="target">{text("Target")}</td>'
        f"<td>{text('AgencyId')}</td><td>{text('UserId')}</td><td>{came_from}</td>"
        f'<td class="no-wrap {"ok" if ok else "bad"}">{"OK" if ok else "FAILED"} {text("StatusCode")}'
        f'<br><small>{text("DurationMs")} ms</small></td><td class="error bad">{error}</td><td>{data}</td></tr>'
    )


def _time(value: datetime | str) -> str:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    moment = moment.replace(tzinfo=UTC)
    return f'<time datetime="{moment:%Y-%m-%dT%H:%M:%SZ}">{moment:%Y-%m-%d %H:%M:%S} UTC</time>'
