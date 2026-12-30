import json

import httpx2
import pytest
from conftest import token

from wp360_mcp.groq import MAX_RESULT, fit

pytestmark = pytest.mark.anyio


async def ask(web, *texts, user=None, **extra):
    messages = [{"role": ("user", "assistant")[i % 2], "content": t} for i, t in enumerate(texts)]
    body = {"messages": messages, "today": "2026-12-30", **extra}
    return await web.post("/api/ask", json=body, headers={"Authorization": f"Bearer {user or token()}"})


def error(status, code="", **headers):
    return httpx2.Response(status, json={"error": {"code": code, "message": "secret detail"}}, headers=headers)


async def test_question_uses_the_tools_as_the_user(web, api):
    api.answers["/offices"] = [{"officeId": "A", "name": "Main"}]
    api.groq = [[("list_offices", {})], "You have one office: Main."]
    user = token()
    answer = await ask(web, *["old"] * 6, "Which offices?", user=user)
    assert answer.json() == {"answer": "You have one office: Main."}
    assert [r.headers["authorization"] for r in api.requests] == [f"Bearer {user}"]
    first, second = api.groq_asked
    assert [m["content"] for m in first["messages"][1:]] == ["old"] * 4 + ["Which offices?"]
    assert "2026-12-30" in first["messages"][0]["content"]
    assert json.loads(second["messages"][-1]["content"])["items"] == [{"officeId": "A", "name": "Main"}]
    assert user not in json.dumps(api.groq_asked)
    assert len(json.dumps(first["tools"])) < 9000


async def test_a_client_is_refused(web, api):
    answer = await ask(web, "Hello", user=token(role_id="5"))
    assert answer.status_code == 403 and "not switched on" in answer.json()["error"]
    assert not api.groq_asked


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
