import json
import time

import httpx2
import jwt
import pytest

from wp360_mcp.config import Settings
from wp360_mcp.server import create_app

PUBLIC = "https://mcp.example.com"
SECRET = "test-only-signing-key-" * 4


def token(secret=SECRET, algorithm="HS512", without=(), **changes):
    """An access token as SaaS.BLL/Services/JwtTokenService.cs of the API makes it."""
    now = int(time.time())
    claims = {
        "agency_id": "7", "user_id": "42", "role_id": "2", "email": "ann@example.com",
        "iss": "SaaS.Api", "aud": "SaaS.Client", "nbf": now, "exp": now + 3600, **changes,
    }  # fmt: skip
    return jwt.encode({k: v for k, v in claims.items() if k not in without}, secret, algorithm)


class FakeApi(httpx2.AsyncBaseTransport):
    """Answers like the WorkProvider360 API and Groq, and remembers what it was asked."""

    def __init__(self):
        self.requests: list[httpx2.Request] = []
        self.down = False
        self.answers: dict[str, object] = {}
        self.groq: list[object] = []  # what Groq answers, in order
        self.groq_asked: list[dict] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "api.groq.com":
            assert request.headers["authorization"] == "Bearer groq-key"
            self.groq_asked.append(json.loads(request.content))
            answer = self.groq.pop(0)
            return answer if isinstance(answer, httpx2.Response) else groq_message(answer)
        self.requests.append(request)
        if self.down:
            raise httpx2.ConnectError("down")
        answer = self.answers.get(request.url.path.removeprefix("/api"), (404, "Not found."))
        if isinstance(answer, tuple):
            return httpx2.Response(answer[0], json={"success": False, "message": answer[1]})
        return httpx2.Response(200, json={"success": True, "data": answer})


def groq_message(answer) -> httpx2.Response:
    """A text, or a list of (tool, arguments) that Groq wants to call."""
    message = {"role": "assistant", "content": answer}
    if isinstance(answer, list):
        calls = [
            {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
            for i, (name, arguments) in enumerate(answer)
        ]
        message = {"role": "assistant", "content": None, "tool_calls": calls}
    return httpx2.Response(200, json={"choices": [{"message": message}]})


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def api():
    return FakeApi()


@pytest.fixture
def settings():
    return Settings("https://api.example.com/api", PUBLIC, SECRET, groq_api_key="groq-key")


@pytest.fixture
async def web(api, settings):
    app = create_app(settings, api)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as client:
            yield client
