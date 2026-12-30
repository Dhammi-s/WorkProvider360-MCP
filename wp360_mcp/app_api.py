"""For the assistant inside the WorkProvider360 app. Only the WorkProvider360 API calls this, never a browser.

1. POST /api/token  with X-App-Key and the user's access token: gives a read-only token for 10 minutes.
2. POST /api/ask    with that token and the conversation: gives the answer.
"""

import json
import secrets
from datetime import date
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .api import ApiError
from .auth import Wp360OAuth
from .config import Settings
from .groq import Groq, GroqError

MAX_BODY = 200_000
MAX_QUESTION = 2000
MAX_EARLIER = 4  # messages; short, because a free Groq key allows few tokens a minute
MAX_EARLIER_TEXT = 700
MAX_HELP = 5000


class AppApi:
    def __init__(self, settings: Settings, oauth: Wp360OAuth, groq: Groq):
        self._settings = settings
        self._oauth = oauth
        self._groq = groq

    async def token(self, request: Request) -> Response:
        key = request.headers.get("x-app-key", "")
        if not self._settings.app_key or not secrets.compare_digest(key.encode(), self._settings.app_key.encode()):
            return _error("The app key is not valid.", 401)
        if not self._settings.groq_api_key:
            return _error("GROQ_API_KEY is not set on the assistant server.", 424)
        body = await _json(request)
        access_token = body.get("accessToken") if body else None
        if not isinstance(access_token, str) or access_token.count(".") != 2:
            return _error("accessToken is missing.", 400)
        try:
            token, seconds = await self._oauth.app_token(access_token)
        except ApiError as e:
            return _error(e.message, 503 if e.is_outage else 403)
        return _answer({"token": token, "expiresIn": seconds})

    async def ask(self, request: Request) -> Response:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        user = self._oauth.load_app_token(token) if scheme.lower() == "bearer" else None
        if user is None:
            return _error("The token is not valid or has expired.", 401)
        question = _question(await _json(request))
        if question is None:
            return _error("The question is empty, too long or not valid.", 400)
        try:
            return _answer({"answer": await self._groq.answer(user, *question)})
        except GroqError as e:
            return _error(str(e), 424)  # not 502: a hosting proxy may replace that with its own page


def _question(body: dict[str, Any] | None) -> tuple[list[dict[str, str]], date, str] | None:
    try:
        messages = [{"role": m["role"], "content": m["content"]} for m in body["messages"]]
        today = date.fromisoformat(body["today"])
        help_text = body.get("help") or ""
        *earlier, last = messages
    except (ValueError, KeyError, TypeError):
        return None
    if not all(m["role"] in ("user", "assistant") and isinstance(m["content"], str) for m in messages):
        return None
    if last["role"] != "user" or not 0 < len(last["content"].strip()) <= MAX_QUESTION or not isinstance(help_text, str):
        return None
    earlier = [{**m, "content": m["content"][:MAX_EARLIER_TEXT]} for m in earlier[-MAX_EARLIER:]]
    return [*earlier, last], today, help_text[:MAX_HELP]


async def _json(request: Request) -> dict[str, Any] | None:
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY:
            return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _answer(data: dict[str, Any]) -> JSONResponse:
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _error(text: str, status: int) -> JSONResponse:
    return JSONResponse({"error": text}, status, {"Cache-Control": "no-store"})
