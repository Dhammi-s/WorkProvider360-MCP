import base64
import json
import time

import httpx2
import pytest
from helpers import call, connect

from wp360_mcp.groq import MAX_RESULT, fit

pytestmark = pytest.mark.anyio
KEY = {"X-App-Key": "k" * 40}


def jwt(agency=7, seconds=3600):
    claims = {"agency_id": str(agency), "exp": int(time.time()) + seconds}
    return f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')}.s"


@pytest.fixture(autouse=True)
def me(api):
    api.answers["/users/me"] = {"userId": 42, "roleId": 2}


async def get_token(web, token=None, headers=KEY):
    return await web.post("/api/token", json={"accessToken": token or jwt()}, headers=headers)


async def ask(web, *texts, token=None, **extra):
    token = token or (await get_token(web)).json()["token"]
    messages = [{"role": ("user", "assistant")[i % 2], "content": t} for i, t in enumerate(texts)]
    body = {"messages": messages, "today": "2026-12-30", **extra}
    return await web.post("/api/ask", json=body, headers={"Authorization": f"Bearer {token}"})


def error(status, code="", **headers):
    return httpx2.Response(status, json={"error": {"code": code, "message": "secret detail"}}, headers=headers)


async def test_there_is_no_public_page(web):
    for path in ("/", "/chat/signed-in", "/api/ask", "/api/token"):
        assert (await web.get(path)).status_code in (404, 405)


async def test_a_token_needs_the_app_key_and_a_real_user(web, api):
    assert (await get_token(web, headers={})).status_code == 401
    assert (await get_token(web, headers={"X-App-Key": "wrong"})).status_code == 401
    assert not api.requests
    assert (await get_token(web, "nonsense")).status_code == 400
    api.answers["/users/me"] = (401, "")
    assert (await get_token(web)).status_code == 403
    api.down = True
    assert (await get_token(web)).status_code == 503


async def test_token_life(web):
    answer = (await get_token(web)).json()
    assert answer["expiresIn"] == 600 and jwt()[:20] not in answer["token"]
    assert (await get_token(web, jwt(seconds=30))).json()["expiresIn"] <= 30
    old = (await get_token(web, jwt(seconds=-1))).json()["token"]
    assert (await ask(web, "Hello", token=old)).status_code == 401


async def test_only_chosen_agencies_and_staff(web, api):
    assert (await get_token(web, jwt(agency=8))).status_code == 403
    api.answers["/users/me"] = {"userId": 9, "roleId": 5}
    assert (await get_token(web)).status_code == 403


async def test_tokens_of_the_app_and_of_assistants_do_not_mix(web):
    _, tokens = await connect(web)
    assert (await ask(web, "Hello", token=tokens["access_token"])).status_code == 401
    assert (await call(web, (await get_token(web)).json()["token"], "tools/list")).status_code == 401


async def test_question_uses_the_tools_as_the_user(web, api):
    api.answers["/offices"] = [{"officeId": "A", "name": "Main"}]
    api.groq = [[("list_offices", {})], "You have one office: Main."]
    user = jwt()
    token = (await get_token(web, user)).json()["token"]
    answer = await ask(web, *["old"] * 6, "Which offices?", token=token, help="Click Offices.")
    assert answer.json() == {"answer": "You have one office: Main."}
    assert api.requests[-2].headers["authorization"] == f"Bearer {user}"
    first, second = api.groq_asked
    assert [m["content"] for m in first["messages"][1:]] == ["old"] * 4 + ["Which offices?"]
    assert "2026-12-30" in first["messages"][0]["content"] and "Click Offices." in first["messages"][0]["content"]
    assert json.loads(second["messages"][-1]["content"])["items"] == [{"officeId": "A", "name": "Main"}]
    assert user not in json.dumps(api.groq_asked) and token not in json.dumps(api.groq_asked)
    assert len(json.dumps(first["tools"])) < 9000


async def test_a_refused_tool_is_told_to_groq(web, api):
    api.answers["/clients/3"] = (403, "x")
    api.groq = [[("get_client", {"client_id": 3}), ("get_client", {"client_id": "x"}), ("no_tool", {})], "Not allowed."]
    assert (await ask(web, "Client 3?")).json()["answer"] == "Not allowed."
    results = [m["content"] for m in api.groq_asked[1]["messages"] if m["role"] == "tool"]
    assert "role does not allow" in results[0] and all("error" in r for r in results)


async def test_groq_that_never_stops(web, api):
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
    api.groq = [reply]
    answer = await ask(web, "Hello")
    assert answer.status_code == 424
    assert text in answer.json()["error"] and "secret" not in answer.text


async def test_short_waits_and_wrong_calls_are_tried_again(web, api):
    api.groq = [error(429, **{"retry-after": "0"}), "Done.", error(400, "tool_use_failed"), "Done."]
    assert (await ask(web, "Hello")).json()["answer"] == "Done."
    assert (await ask(web, "Hello")).json()["answer"] == "Done."


async def test_wrong_questions(web, api):
    for texts, extra in (
        ([""], {}),
        (["x" * 2001], {}),
        (["a", "b"], {}),
        ([], {}),
        (["a"], {"today": "x"}),
        (["a"], {"help": 5}),
        (["a"], {"messages": [{"role": "system", "content": "x"}]}),
    ):
        assert (await ask(web, *texts, **extra)).status_code == 400
    assert not api.groq_asked


def test_long_lists_are_cut_at_whole_rows():
    text = fit({"total": 90, "page": 1, "items": [{"n": i, "text": "é" * 100} for i in range(90)]})
    data = json.loads(text)
    assert len(text) <= MAX_RESULT and 10 < len(data["items"]) < 90
    assert data["total"] == 90 and str(len(data["items"])) in data["note"]
    assert len(fit({"notes": "x" * 9000})) < MAX_RESULT + 20
