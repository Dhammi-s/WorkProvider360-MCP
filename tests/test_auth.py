import base64
import json
import time
from dataclasses import replace

import pytest
from conftest import SECRET, token

from wp360_mcp.auth import ProjectTokens

pytestmark = pytest.mark.anyio


async def test_agency_user_and_role_come_from_the_token(settings):
    user = ProjectTokens(settings).read(token(agency_id="12", user_id="5", role_id="4"))
    assert (user.agency_id, user.user_id, user.role_id) == (12, 5, 4)


def unsigned():
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    claims = {"agency_id": "7", "user_id": "1", "role_id": "1", "iss": "SaaS.Api", "aud": "SaaS.Client"}
    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part({**claims, 'exp': int(time.time()) + 999})}."


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "x.y.z",
        unsigned(),
        token(secret="another-key-" * 8),
        token(algorithm="HS256"),
        token(iss="WP360.Monitoring"),
        token(aud="SaaS.Training"),  # signed with the same key by the training portal
        token(exp=int(time.time()) - 120),
        token(without=["exp"]),
        token(without=["agency_id"]),
        token(agency_id="all"),
        token()[:-6] + "AAAAAA",
    ],
)
async def test_other_tokens_are_refused(web, settings, api, bad):
    assert ProjectTokens(settings).read(bad) is None
    headers = {"Authorization": f"Bearer {bad}"}
    assert (await web.post("/api/ask", json={}, headers=headers)).status_code == 401
    assert (await web.post("/mcp", json={}, headers=headers)).status_code == 401
    assert not api.requests and not api.groq_asked


async def test_clients_and_other_agencies(settings):
    every, some = ProjectTokens(settings), ProjectTokens(replace(settings, agencies=frozenset({7})))
    assert await every.verify_token(token(role_id="5")) is None
    assert await every.verify_token(token(agency_id="99")) is not None
    assert await some.verify_token(token()) is not None
    assert await some.verify_token(token(agency_id="99")) is None


async def test_nothing_is_public(web):
    for path in ("/", "/login", "/register", "/authorize", "/.well-known/oauth-authorization-server"):
        assert (await web.get(path)).status_code == 404
    assert (await web.post("/token")).status_code == 404
    assert (await web.post("/mcp", json={})).status_code == 401
    assert (await web.post("/api/ask", json={})).status_code == 401
    assert (await web.get("/health")).json()["status"] == "ok"
    assert SECRET not in (await web.get("/health")).text
