"""POST /api/ask: the assistant inside the WorkProvider360 app. The API calls it with the user's own access token."""

import json
from datetime import date
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .auth import ProjectTokens
from .config import Settings
from .groq import Groq, GroqError
from .log import here, note_failure

MAX_BODY = 200_000
MAX_QUESTION = 2000
MAX_EARLIER = 4  # messages; short, because a free Groq key allows few tokens a minute
MAX_EARLIER_TEXT = 700


class AppApi:
    def __init__(self, settings: Settings, tokens: ProjectTokens, groq: Groq):
        self._settings = settings
        self._tokens = tokens
        self._groq = groq

    async def ask(self, request: Request) -> Response:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        user = self._tokens.read(token) if scheme.lower() == "bearer" else None
        if user is None:
            return _error("The token is not valid or has expired.", 401)
        if not self._tokens.allows(user):
            return _error("Live data is not switched on for you or your agency.", 403)
        if not self._settings.groq_api_key:
            return _error("GROQ_API_KEY is not set on the assistant server.", 424)
        question = _question(await _json(request))
        if question is None:
            return _error("The question is empty, too long or not valid.", 400)
        try:
            return JSONResponse({"answer": await self._groq.answer(user, *question)}, headers={"Cache-Control": "no-store"})
        except GroqError as e:
            note_failure(e)
            return _error(str(e), 424)  # not 502: a hosting proxy may replace that with its own page


def _question(body: Any) -> tuple[list[dict[str, str]], date] | None:
    try:
        messages = [{"role": m["role"], "content": m["content"]} for m in body["messages"]]
        today = date.fromisoformat(body["today"])
        *earlier, last = messages
    except (ValueError, KeyError, TypeError):
        return None
    if not all(m["role"] in ("user", "assistant") and isinstance(m["content"], str) for m in messages):
        return None
    if last["role"] != "user" or not 0 < len(last["content"].strip()) <= MAX_QUESTION:
        return None
    return [*({**m, "content": m["content"][:MAX_EARLIER_TEXT]} for m in earlier[-MAX_EARLIER:]), last], today


async def _json(request: Request) -> Any:
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY:
            return None
    try:
        return json.loads(body)
    except ValueError:
        return None


def _error(text: str, status: int) -> JSONResponse:
    note_failure(text, here(up=1))
    return JSONResponse({"error": text}, status, {"Cache-Control": "no-store"})
