"""Answers a question with Groq. The tools run here, so Groq gets the results it needs but never the token."""

import asyncio
import json
from datetime import date
from typing import Any

import httpx2
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .auth import UserToken
from .log import here, step
from .tools import INSTRUCTIONS

URL = "https://api.groq.com/openai/v1/chat/completions"
MAX_ROUNDS = 6
MAX_RESULT = 6000  # characters; a free Groq key allows about 8000 tokens a minute for everything together
MAX_WAIT_SECONDS = 25

_SYSTEM = (
    INSTRUCTIONS
    + """
- Call tools to get facts; never invent data. Leave out parameters that you do not need. Use page_size 20 or less.
- Say when a list is not complete, and give the total.
- Answer briefly in the language of the question, in plain text with simple "- " lists. No tables, no Markdown.
- Only help with this agency's data. For questions about how to use the app, say: choose "App help" below the chat.
Today is """
)


class GroqError(Exception):
    """The text can be shown to the user."""


class Groq:
    def __init__(
        self, api_key: str, model: str, server: MCPServer, transport: httpx2.AsyncBaseTransport | None = None
    ):
        self._key = api_key
        self._model = model
        self._server = server
        self._http = httpx2.AsyncClient(timeout=httpx2.Timeout(60, connect=15), transport=transport)
        self._tools: list[dict[str, Any]] = []

    async def answer(self, user: UserToken, history: list[dict[str, str]], today: date) -> str:
        if not self._tools:
            self._tools = [_describe(t) for t in await self._server.list_tools()]
        system = {"role": "system", "content": f"{_SYSTEM}{today:%A} {today.isoformat()}."}
        messages: list[dict[str, Any]] = [system, *history]
        for _ in range(MAX_ROUNDS):
            reply = await self._complete(messages)
            calls = reply.get("tool_calls") or []
            if not calls:
                return (reply.get("content") or "").strip() or "Groq gave no answer. Ask again in other words."
            messages.append({"role": "assistant", "content": reply.get("content") or "", "tool_calls": calls})
            for call in calls:
                content = await self._run(user, call["function"])
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
        return "This question needs too many steps. Ask for a smaller part of it."

    async def _run(self, user: UserToken, function: dict[str, Any]) -> str:
        reset = auth_context_var.set(AuthenticatedUser(user))  # what /mcp does for other assistants
        try:
            arguments = json.loads(function.get("arguments") or "{}") or {}
            result = await self._server.call_tool(function["name"], arguments)
            return fit(result.structured_content or {})
        except ToolError as e:
            return json.dumps({"error": str(e)[:500]})
        except (ValueError, TypeError):
            return json.dumps({"error": "The arguments are not valid."})
        finally:
            auth_context_var.reset(reset)

    async def _complete(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        body = {
            "model": self._model,
            "messages": messages,
            "tools": self._tools,
            "temperature": 0.2,
            "max_completion_tokens": 1500,
        }
        if "gpt-oss" in self._model:
            body["reasoning_effort"] = "low"
        for last_try in (False, True):
            with step("Groq", f"POST {URL}", messages[-1]["content"]) as line:
                try:
                    response = await self._http.post(URL, headers={"Authorization": f"Bearer {self._key}"}, json=body)
                except httpx2.HTTPError:
                    raise GroqError("Groq cannot be reached right now. Try again in a moment.") from None
                line.StatusCode = response.status_code
                if response.is_success:
                    line.Output = message = response.json()["choices"][0]["message"]
                    return message
                line.fail(f"Groq answered HTTP {response.status_code}: {response.text}", here())
            code = _error_code(response)
            if last_try:
                break
            if response.status_code == 429 and (wait := _seconds(response)) <= MAX_WAIT_SECONDS:
                await asyncio.sleep(wait)
            elif code != "tool_use_failed":  # the model wrote a wrong tool call; a second try mostly works
                break
        raise GroqError(_refusal(response, code))


def fit(result: dict[str, Any]) -> str:
    """Fits a result in the limits of Groq by leaving out the last rows, and says so."""
    text = _json(result)
    rows = result.get("items")
    while len(text) > MAX_RESULT and isinstance(rows, list) and len(rows) > 1:
        rows = rows[: len(rows) * MAX_RESULT // (len(text) + 1) or 1]
        note = f"Only the first {len(rows)} rows of this page fit. Use filters or a smaller page_size for the rest."
        text = _json({**result, "items": rows, "note": note})
    return text if len(text) <= MAX_RESULT else text[:MAX_RESULT] + "… (shortened)"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _describe(tool: Any) -> dict[str, Any]:
    """A tool in Groq's format, without the limits that the server checks anyway: they cost tokens every time."""
    schema = tool.input_schema
    properties = {name: _short(p) for name, p in schema.get("properties", {}).items()}
    parameters = {"type": "object", "properties": properties, "required": schema.get("required", [])}
    return {"type": "function", "function": {"name": tool.name, "description": tool.description, "parameters": parameters}}


def _short(schema: dict[str, Any]) -> dict[str, Any]:
    kind = next((s for s in schema.get("anyOf", []) if s.get("type") != "null"), schema)
    merged = {**kind, **{k: v for k, v in schema.items() if k == "description"}}
    return {k: v for k, v in merged.items() if k in ("type", "enum", "description")}


def _error_code(response: httpx2.Response) -> str:
    try:
        return str(response.json()["error"].get("code") or "")[:60]
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def _seconds(response: httpx2.Response) -> float:
    try:
        return float(response.headers["retry-after"]) + 0.5
    except (KeyError, ValueError):
        return float("inf")


def _refusal(response: httpx2.Response, code: str) -> str:
    status = response.status_code
    if status == 401:
        return "Groq does not accept the key. Check GROQ_API_KEY in the settings of the server."
    if status == 429:
        wait = _seconds(response)
        if wait <= 120:
            return f"The limit of the Groq key is reached. Try again in {int(wait) + 1} seconds."
        return "The limit of the Groq key is reached. Try again later, or use a paid Groq plan."
    if status == 413:
        return "This question needs more data than the Groq key allows. Ask for a shorter period or fewer rows."
    if status == 404 or code == "model_not_found":
        return "Groq does not know the model. Check GROQ_MODEL in the settings of the server."
    return "Groq could not answer this. Try again, or ask in other words."
