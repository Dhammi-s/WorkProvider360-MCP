import json
from dataclasses import replace
from datetime import datetime, timezone

import httpx2
import pytest
from conftest import PUBLIC
from helpers import exchange, register, submit

from wp360_mcp.groq import MAX_RESULT, fit
from wp360_mcp.server import create_app

pytestmark = pytest.mark.anyio
TODAY = datetime.now(timezone.utc).date().isoformat()


async def sign_in(web):
    login = (await web.get("/")).headers["location"]
    done = await submit(web, login)
    return await web.get(done.headers["location"])


async def ask(web, *texts, origin=PUBLIC, **extra):
    roles = ("user", "assistant")
    messages = [{"role": roles[i % 2], "content": t} for i, t in enumerate(texts)]
    return await web.post("/chat/ask", json={"messages": messages, "today": TODAY, **extra}, headers={"Origin": origin})


def error(status, code="", **headers):
    return httpx2.Response(status, json={"error": {"code": code, "message": "secret detail"}}, headers=headers)


async def test_sign_in_opens_the_chat(web):
    back = await sign_in(web)
    assert back.headers["location"] == "/"
    cookie = next(c for c in back.headers.get_list("set-cookie") if c.startswith("__Host-wp360="))
    assert "HttpOnly" in cookie and "Secure" in cookie and len(cookie) < 4000
    page = await web.get("/")
    assert page.status_code == 200 and "sent to\nGroq" in page.text
    assert "script-src 'nonce-" in page.headers["content-security-policy"]


async def test_question_uses_the_tools_as_the_user(web, api):
    await sign_in(web)
    api.answers["/offices"] = [{"officeId": "A", "name": "Main"}]
    api.groq = [[("list_offices", {})], "You have one office: Main."]
    answer = await ask(web, "Hello", "Hi", "Which offices?")
    assert answer.json() == {"answer": "You have one office: Main."}
    assert api.requests[-2].headers["authorization"] == "Bearer wp-access-1"
    first, second = api.groq_asked
    assert [m["content"] for m in first["messages"][1:]] == ["Hello", "Hi", "Which offices?"]
    assert TODAY in first["messages"][0]["content"]
    assert json.loads(second["messages"][-1]["content"])["items"] == [{"officeId": "A", "name": "Main"}]
    assert "wp-access" not in json.dumps(api.groq_asked)
    assert len(json.dumps(first["tools"])) < 9000


async def test_a_refused_tool_is_told_to_groq(web, api):
    await sign_in(web)
    api.answers["/clients/3"] = (403, "x")
    api.groq = [[("get_client", {"client_id": 3}), ("get_client", {"client_id": "x"}), ("no_tool", {})], "Not allowed."]
    assert (await ask(web, "Client 3?")).json()["answer"] == "Not allowed."
    results = [m["content"] for m in api.groq_asked[1]["messages"] if m["role"] == "tool"]
    assert "role does not allow" in results[0] and all("error" in r for r in results)


async def test_groq_that_never_stops(web, api):
    await sign_in(web)
    api.answers["/offices"] = []
    api.groq = [[("list_offices", {})]] * 10
    assert "too many steps" in (await ask(web, "Loop")).json()["answer"]


@pytest.mark.parametrize(
    ("reply", "text"),
    [
        (error(401), "GROQ_API_KEY"),
        (error(429, **{"retry-after": "60"}), "in 61 seconds"),
        (error(429, **{"retry-after": "9000"}), "Try again later"),
        (error(413), "shorter period"),
        (error(404, "model_not_found"), "GROQ_MODEL"),
        (error(500), "could not answer"),
    ],
)
async def test_groq_errors_are_explained(web, api, reply, text):
    await sign_in(web)
    api.groq = [reply]
    answer = await ask(web, "Hello")
    assert answer.status_code == 424
    assert text in answer.json()["error"] and "secret" not in answer.text


async def test_short_waits_and_wrong_calls_are_tried_again(web, api):
    await sign_in(web)
    api.groq = [error(429, **{"retry-after": "0"}), "Done."]
    assert (await ask(web, "Hello")).json()["answer"] == "Done."
    api.groq = [error(400, "tool_use_failed"), "Done."]
    assert (await ask(web, "Hello")).json()["answer"] == "Done."


async def test_only_the_chat_page_of_a_signed_in_user_can_ask(web, api):
    assert (await ask(web, "Hello")).status_code == 401
    await sign_in(web)
    assert (await ask(web, "Hello", origin="https://evil.example")).status_code == 403
    assert (await ask(web, "")).status_code == 400
    assert (await ask(web, "x" * 2001)).status_code == 400
    assert (await ask(web, "Hello", messages=[{"role": "system", "content": "x"}])).status_code == 400
    assert (await ask(web, "Hello", today="x")).status_code == 400
    assert not api.groq_asked


async def test_sign_out(web, api):
    await sign_in(web)
    await web.post("/chat/sign-out", headers={"Origin": PUBLIC})
    assert (await ask(web, "Hello")).status_code == 401
    assert not any("logout" in str(r.url) for r in api.requests)  # it would end the web and Android sessions too


async def test_another_agency_is_refused(web, api, settings):
    app = create_app(replace(settings, chat_agencies=frozenset({8})), api)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as other:
        await sign_in(other)
        assert (await ask(other, "Hello")).status_code == 401
        page = await other.get("/")
        assert page.status_code == 403 and "Your Agency ID is 7" in page.text


async def test_without_settings_the_page_says_what_is_missing(api, settings):
    app = create_app(replace(settings, groq_api_key=""), api)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=PUBLIC) as other:
        assert "Add GROQ_API_KEY in the settings" in (await other.get("/")).text


async def test_a_sign_in_started_elsewhere_is_ignored(web):
    login = (await web.get("/")).headers["location"]
    done = (await submit(web, login)).headers["location"]
    web.cookies.clear()
    assert "set-cookie" not in {k for k, v in (await web.get(done)).headers.items() if "wp360=" in v}
    assert (await web.get("/")).status_code == 303


async def test_chat_and_assistant_sign_ins_do_not_mix(web):
    login = (await web.get("/")).headers["location"]
    done = (await submit(web, login)).headers["location"]
    client = (await register(web)).json()
    code = httpx2.URL(done).params["code"]
    assert (await exchange(web, client, code)).json()["error"] == "invalid_grant"
    assert (await exchange(web, {"client_id": "chat"}, code)).status_code == 401
    await web.get(done)
    assert (await web.get("/")).status_code == 200


async def test_the_session_is_renewed(web, api):
    api.minutes = 1
    await sign_in(web)
    api.minutes = 60
    api.groq = ["One.", "Two."]
    assert (await ask(web, "Hello")).json()["answer"] == "One."
    assert (await ask(web, "Hello")).json()["answer"] == "Two."
    assert api.logins == 2  # signed in once, renewed once
    api.minutes = 1


def test_long_lists_are_cut_at_whole_rows():
    text = fit({"total": 90, "page": 1, "items": [{"n": i, "text": "é" * 100} for i in range(90)]})
    data = json.loads(text)
    assert len(text) <= MAX_RESULT and 10 < len(data["items"]) < 90
    assert data["total"] == 90 and str(len(data["items"])) in data["note"]
    assert len(fit({"notes": "x" * 9000})) < MAX_RESULT + 20
