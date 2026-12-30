import base64
import json
import re
import time
from dataclasses import replace

import httpx2
import pytest
from conftest import PUBLIC, SECRET, token

from wp360_mcp.log import MAX_TEXT, LogStore
from wp360_mcp.server import create_app

pytestmark = pytest.mark.anyio

PASSWORD = "only-for-these-tests"
DATABASE = {"server": "db", "database": "mon", "user": "u", "password": "p"}
SIGN_IN = {"Authorization": "Basic " + base64.b64encode(f"x:{PASSWORD}".encode()).decode()}


class FakeDatabase:
    """Takes the place of pymssql.connect."""

    def __init__(self):
        self.down = False
        self.saved: list[dict] = []
        self.asked: list[tuple] = []

    def connect(self, **settings):
        assert settings["encryption"] == "require"
        if self.down:
            raise OSError("the server was not found")
        return self

    def cursor(self, as_dict=False):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, sql, values):
        if "usp_McpLog_Add" in sql:
            self.saved += json.loads(values[0])
        else:
            self.asked.append(values)

    def fetchall(self):
        return [{**line, "LogId": i} for i, line in enumerate(self.saved, 1)]


@pytest.fixture
def database(monkeypatch):
    fake = FakeDatabase()
    monkeypatch.setattr("wp360_mcp.log.pymssql.connect", fake.connect)
    return fake


@pytest.fixture
def settings(settings, database):
    return replace(settings, monitoring_db=DATABASE, log_enabled=True, logs_password=PASSWORD)


@pytest.fixture
async def logged(api, settings, database):
    """Runs calls on a server that then stops, and gives the saved lines."""

    async def run(*calls):
        app = create_app(settings, api)
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as web:
                for call in calls:
                    await call(web)
        return database.saved

    return run


def ask(text="Which offices?", user=None, **headers):
    body = {"messages": [{"role": "user", "content": text}], "today": "2026-12-30"}
    headers = {"Authorization": f"Bearer {user or token()}", **headers}
    return lambda web: web.post("/api/ask", json=body, headers=headers)


async def test_every_step_is_a_line(logged, api):
    api.answers["/offices"] = [{"officeId": "A", "name": "Main"}]
    api.groq = [[("list_offices", {})], "One office."]
    user = token()
    lines = await logged(ask(user=user, **{"X-Forwarded-For": "203.0.113.9, 10.0.0.1", "User-Agent": "api"}))
    assert [(line["Step"], line["Target"], line["StatusCode"]) for line in lines] == [
        ("Groq", "POST https://api.groq.com/openai/v1/chat/completions", 200),
        ("API", "GET https://api.example.com/api/offices", 200),
        ("Tool", "list_offices", None),
        ("Groq", "POST https://api.groq.com/openai/v1/chat/completions", 200),
        ("Request", f"POST {PUBLIC}/api/ask", 200),
    ]
    assert {(line["AgencyId"], line["UserId"], line["Success"]) for line in lines} == {(7, 42, True)}
    assert len({line["RequestId"] for line in lines}) == 1
    request = lines[-1]
    assert (request["CallerIp"], request["CallerAgent"]) == ("203.0.113.9", "api")
    assert "Which offices?" in request["Input"] and "One office." in request["Output"]
    assert "Main" in lines[1]["Output"]
    text = json.dumps(lines)
    assert not any(secret in text for secret in (user, SECRET, "groq-key", PASSWORD))


async def test_a_failure_has_its_line_of_code(logged, api):
    api.answers["/offices"] = (500, "SQL timeout")
    api.groq = [[("list_offices", {}), ("list_visits", {})], httpx2.Response(401, json={"error": {"message": "bad key"}})]
    api_line, tool, wrong_arguments, groq, request = (await logged(ask()))[1:]
    assert "SQL timeout" in api_line["Output"] and api_line["StatusCode"] == 500
    assert re.fullmatch(r"wp360_mcp/api\.py:\d+ in get", api_line["ErrorLocation"])
    assert tool["ErrorLocation"] == api_line["ErrorLocation"]
    assert wrong_arguments["Target"] == "list_visits" and "from_date" in wrong_arguments["Error"]
    assert "bad key" in groq["Error"] and groq["ErrorLocation"].startswith("wp360_mcp/groq.py:")
    assert "GROQ_API_KEY" in request["Error"] and request["StatusCode"] == 424
    assert not any(line["Success"] for line in (api_line, tool, wrong_arguments, groq, request))


async def test_an_api_that_is_down(logged, api):
    api.down = True
    api.groq = [[("list_offices", {})], "Sorry."]
    lines = await logged(ask())
    assert "ConnectError: down" in lines[1]["Error"] and lines[1]["StatusCode"] is None
    assert lines[-1]["Success"]  # the user did get an answer


async def test_refused_requests(logged):
    lines = await logged(
        ask(user=token(secret="another-key-" * 8)),
        ask(user=token(role_id="5")),
        ask(text=""),
        lambda web: web.get("/wp-login.php?x=1"),
        lambda web: web.get("/health"),
        lambda web: web.get("/"),
    )
    assert [line["StatusCode"] for line in lines] == [401, 403, 400, 404, 401]  # a health check that works is no line
    assert "Signature verification failed" in lines[0]["Error"] and "auth.py" in lines[0]["ErrorLocation"]
    assert lines[0]["AgencyId"] is None and lines[1]["AgencyId"] == 7
    assert re.fullmatch(r"wp360_mcp/app_api\.py:\d+ in ask", lines[2]["ErrorLocation"])
    assert lines[3]["Target"] == f"GET {PUBLIC}/wp-login.php?x=1"


async def test_calls_of_other_assistants(logged, api):
    api.answers["/offices"] = []
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_offices", "arguments": {}}}
    headers = {"Authorization": f"Bearer {token()}", "Accept": "application/json, text/event-stream"}
    lines = await logged(lambda web: web.post("/mcp", json=call, headers=headers))
    assert [line["Step"] for line in lines] == ["API", "Tool", "Request"]
    assert {(line["AgencyId"], line["UserId"]) for line in lines} == {(7, 42)}
    assert len({line["RequestId"] for line in lines}) == 1


async def test_a_crash_is_logged(logged, monkeypatch):
    async def crash(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr("wp360_mcp.groq.Groq.answer", crash)

    async def call(web):
        with pytest.raises(RuntimeError):
            await ask()(web)

    (line,) = await logged(call)
    assert (line["StatusCode"], line["Error"]) == (500, "RuntimeError: boom")
    assert "app_api.py" in line["ErrorLocation"]


async def test_long_and_broken_texts_can_be_saved(logged, api):
    api.answers["/offices"] = [{"name": "é" * 50_000}]
    api.groq = [[("list_offices", {}), ("find_staff", {"search": "\ud83d"})], "Done."]
    lines = await logged(ask())
    assert all(len(line["Output"] or "") < MAX_TEXT + 20 for line in lines)
    json.dumps(lines, ensure_ascii=False).encode()  # half an emoji cannot be saved; it must not block the rest


async def test_a_database_that_is_down_never_breaks_an_answer(api, settings, database, monkeypatch):
    monkeypatch.setattr(LogStore, "RETRY_SECONDS", 0.05)
    database.down = True
    api.groq = ["Fine."]
    app = create_app(settings, api)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as web:
            assert (await ask()(web)).json() == {"answer": "Fine."}
            page = (await web.get("/", headers=SIGN_IN)).text
            assert "Fine." in page and "the memory of this server" in page and "the server was not found" in page
            database.down = False
            end = time.monotonic() + 5
            while not database.saved and time.monotonic() < end:
                time.sleep(0.02)
    assert [line["Step"] for line in database.saved] == ["Groq", "Request"]


async def test_the_page(web, api, database):
    for headers in ({}, {"Authorization": "Basic x"}, {"Authorization": "Basic " + base64.b64encode(b"x:y").decode()},
                    {"Authorization": f"Bearer {token()}"}):  # fmt: skip
        answer = await web.get("/", headers=headers)
        assert answer.status_code == 401 and answer.headers["www-authenticate"].startswith("Basic")
    api.groq = ["<script>alert(1)</script>"]
    await ask("<img src=x>")(web)
    end = time.monotonic() + 5
    while not any(line["Step"] == "Request" and line["Success"] for line in database.saved) and time.monotonic() < end:
        time.sleep(0.02)
    answer = await web.get("/?agency=7&user=x&failed=1", headers=SIGN_IN)
    assert database.asked == [(7, None, 1, None)]
    assert answer.headers["cache-control"] == "no-store" and "'unsafe" not in answer.headers["content-security-policy"]
    assert "&lt;script&gt;alert(1)" in answer.text and "&lt;img src=x&gt;" in answer.text
    assert "<script>alert" not in answer.text and "<img" not in answer.text
    assert "Answers with a problem: HTTP 404" in answer.text and "the monitoring database" in answer.text


async def test_switched_off_saves_nothing_and_the_rest_works(api, settings, database):
    api.groq = ["Fine."]
    app = create_app(replace(settings, log_enabled=False), api)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as web:
            assert (await ask()(web)).json() == {"answer": "Fine."}
            page = (await web.get("/", headers=SIGN_IN)).text
    assert "Saving is switched off" in page and "Fine." in page
    assert not database.saved and not database.asked


async def test_no_page_without_a_password(api, settings):
    app = create_app(replace(settings, logs_password=""), api)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as web:
        assert (await web.get("/", headers=SIGN_IN)).status_code == 404


async def test_database_errors_are_short():
    note = "DB-Lib error message 20018, severity 16:\nGeneral SQL Server error: Check messages from the SQL Server\n"
    missing = Exception(2812, f"Could not find stored procedure 'dbo.usp_McpLog_Add'.{note}".encode())
    away = Exception((20002, "DB-Lib error message 20002, severity 9:\nTDS server connection failed (db)\n"))
    assert LogStore.explain(missing) == "Could not find stored procedure 'dbo.usp_McpLog_Add'."
    assert LogStore.explain(away) == "TDS server connection failed (db)"
