import json
from datetime import datetime, timedelta, timezone

import httpx2
import pytest

from wp360_mcp.config import Settings
from wp360_mcp.server import create_app

PUBLIC = "https://mcp.example.com"


class FakeApi(httpx2.AsyncBaseTransport):
    """Answers like the WorkProvider360 API and remembers what it was asked."""

    def __init__(self):
        self.requests: list[httpx2.Request] = []
        self.role_id = 2
        self.valid_refresh = "refresh-1"
        self.logins = 0
        self.down = False
        self.answers: dict[str, object] = {}
        self.minutes = 60
        self.groq: list[object] = []  # what Groq answers, in order
        self.groq_asked: list[dict] = []

    def session(self) -> dict:
        self.logins += 1
        self.valid_refresh = f"refresh-{self.logins}"
        expires = datetime.now(timezone.utc) + timedelta(minutes=self.minutes)
        return {
            "accessToken": f"wp-access-{self.logins}",
            "refreshToken": self.valid_refresh,
            "accessTokenExpiresOn": expires.strftime("%Y-%m-%dT%H:%M:%S.1234567Z"),
            "agencyId": 7,
            "userId": 42,
            "roleId": self.role_id,
        }

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.down:
            raise httpx2.ConnectError("down")
        if request.url.host == "api.groq.com":
            assert request.headers["authorization"] == "Bearer groq-key"
            self.groq_asked.append(json.loads(request.content))
            answer = self.groq.pop(0)
            return answer if isinstance(answer, httpx2.Response) else groq_message(answer)
        path = request.url.path.removeprefix("/api")
        if path == "/auth/login":
            if json.loads(request.content)["password"] != "right":
                return self.fail(401, "Invalid email or password.")
            return self.ok(self.session())
        if path == "/auth/refresh-token":
            if json.loads(request.content)["refreshToken"] != self.valid_refresh:
                return self.fail(401, "Refresh token is invalid or expired.")
            return self.ok(self.session())
        if path in self.answers:
            answer = self.answers[path]
            return self.fail(*answer) if isinstance(answer, tuple) else self.ok(answer)
        return self.fail(404, "Not found.")

    @staticmethod
    def ok(data) -> httpx2.Response:
        return httpx2.Response(200, json={"success": True, "data": data})

    @staticmethod
    def fail(status: int, message: str) -> httpx2.Response:
        return httpx2.Response(status, json={"success": False, "message": message})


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
    return Settings(
        api_url="https://api.example.com/api",
        public_url=PUBLIC,
        token_secret="x" * 40,
        redirect_hosts=frozenset({"claude.ai", "localhost"}),
        app_key="k" * 40,
        groq_api_key="groq-key",
        chat_agencies=frozenset({7}),
    )


@pytest.fixture
async def web(api, settings):
    app = create_app(settings, api)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as client:
            yield client
