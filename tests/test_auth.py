import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import CALLBACK, call, connect, exchange, open_login, refresh, register, submit

pytestmark = pytest.mark.anyio


async def test_discovery_points_to_this_server(web):
    refused = await web.post("/mcp", json={})
    assert refused.status_code == 401
    assert "https://mcp.example.com/.well-known/oauth-protected-resource/mcp" in refused.headers["www-authenticate"]
    resource = (await web.get("/.well-known/oauth-protected-resource/mcp")).json()
    assert resource["resource"] == "https://mcp.example.com/mcp"
    metadata = (await web.get("/.well-known/oauth-authorization-server")).json()
    assert metadata["registration_endpoint"] == "https://mcp.example.com/register"
    assert metadata["issuer"].rstrip("/") == "https://mcp.example.com"


async def test_sign_in_and_first_call(web, api):
    client, tokens = await connect(web)
    login = api.requests[0]
    assert login.headers["x-tenant-id"] == "7"
    assert login.headers["x-forwarded-for"] == "203.0.113.9"
    assert json.loads(login.content) == {"email": "ann@example.com", "password": "right"}
    assert tokens["expires_in"] <= 3600
    assert "wp-access" not in tokens["access_token"] + tokens["refresh_token"]
    assert len((await call(web, tokens["access_token"], "tools/list")).json()["result"]["tools"]) > 15


async def test_returns_state_and_says_who_asks(web):
    client = (await register(web, name="<b>Evil</b>")).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    page = await web.get(login)
    assert "&lt;b&gt;Evil" in page.text and "<b>Evil" not in page.text and "claude.ai" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    done = await submit(web, login)
    assert done.status_code == 303
    assert parse_qs(urlsplit(done.headers["location"]).query)["state"] == ["st&1"]


@pytest.mark.parametrize("uri", ["https://evil.example/cb", "http://claude.ai/cb", "https://claude.ai.evil.example/cb"])
async def test_other_return_addresses_are_refused(web, uri):
    assert (await register(web, uri)).status_code == 400


async def test_local_assistants_may_use_http(web):
    assert (await register(web, "http://localhost:3334/callback")).status_code == 201


async def test_a_return_address_that_was_not_registered_gets_no_redirect(web):
    client = (await register(web)).json()
    answer = await open_login(web, client["client_id"], redirect="https://claude.ai/other")
    assert answer.status_code == 400


async def test_wrong_password_shows_the_reason_and_keeps_no_password(web):
    client = (await register(web)).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    answer = await submit(web, login, password="wrong-secret")
    assert answer.status_code == 400
    assert "Invalid email or password." in answer.text
    assert "ann@example.com" in answer.text and "wrong-secret" not in answer.text


async def test_too_many_tries(web, api):
    client = (await register(web)).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    for _ in range(10):
        await submit(web, login, password="wrong")
    assert (await submit(web, login)).status_code == 429
    assert len(api.requests) == 10
    assert (await submit(web, login, email="bob@example.com")).status_code == 303


async def test_clients_cannot_connect(web, api):
    api.role_id = 5
    client = (await register(web)).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    answer = await submit(web, login)
    assert "Only agency staff" in answer.text and "location" not in answer.headers


async def test_agency_web_address(web, api):
    client = (await register(web)).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    await submit(web, login, agency=" https://Sunrise.example.com/login ")
    assert api.requests[0].headers["x-tenant-domain"] == "sunrise.example.com"
    assert "Enter your Agency ID" in (await submit(web, login, agency="a b\r\nX: 1")).text


async def test_code_works_once_and_needs_the_verifier(web):
    client = (await register(web)).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    code = parse_qs(urlsplit((await submit(web, login)).headers["location"]).query)["code"][0]
    assert (await exchange(web, client, code, code_verifier="w" * 64)).json()["error"] == "invalid_grant"
    other = (await register(web)).json()
    assert (await exchange(web, other, code)).json()["error"] == "invalid_grant"
    assert (await exchange(web, client, code)).status_code == 200
    assert (await exchange(web, client, code)).json()["error"] == "invalid_grant"


async def test_client_with_secret(web):
    client = (await register(web, method="client_secret_post")).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    code = parse_qs(urlsplit((await submit(web, login)).headers["location"]).query)["code"][0]
    assert (await exchange(web, client, code, client_secret="wrong")).status_code == 401
    assert (await exchange(web, client, code, client_secret=client["client_secret"])).status_code == 200


async def test_tokens_cannot_be_swapped_or_changed(web):
    client, tokens = await connect(web)
    for bad in (tokens["refresh_token"], client["client_id"], tokens["access_token"][:-4] + "AAAA", "x"):
        assert (await call(web, bad, "tools/list")).status_code == 401
    assert (await refresh(web, client, tokens["access_token"])).json()["error"] == "invalid_grant"
    other = (await register(web)).json()
    assert (await refresh(web, other, tokens["refresh_token"])).json()["error"] == "invalid_grant"


async def test_refresh_renews_and_an_ended_session_ends_the_connection(web, api):
    client, tokens = await connect(web)
    renewed = (await refresh(web, client, tokens["refresh_token"])).json()
    assert renewed["access_token"] != tokens["access_token"]
    assert api.requests[-1].headers["x-tenant-id"] == "7"
    api.valid_refresh = "signed out on the web"
    assert (await refresh(web, client, renewed["refresh_token"])).json()["error"] == "invalid_grant"


async def test_the_same_refresh_twice_does_not_sign_out(web, api):
    client, tokens = await connect(web)
    both = await asyncio.gather(*(refresh(web, client, tokens["refresh_token"]) for _ in range(2)))
    assert both[0].json() == both[1].json() and both[0].status_code == 200
    assert api.logins == 2


async def test_an_outage_does_not_end_the_connection(web, api):
    client, tokens = await connect(web)
    api.down = True
    assert (await refresh(web, client, tokens["refresh_token"])).status_code == 503
    api.down = False
    assert (await refresh(web, client, tokens["refresh_token"])).status_code == 200


async def test_expired_session_is_refused(web, api):
    api.minutes = -1
    _, tokens = await connect(web)
    assert (await call(web, tokens["access_token"], "tools/list")).status_code == 401


async def test_old_sign_in_page(web):
    assert (await web.get("/login?request=nonsense")).status_code == 400
    assert (await web.post("/login", data={"request": "nonsense"})).status_code == 400


async def test_another_host_name_is_refused(web):
    _, tokens = await connect(web)
    answer = await web.post(
        "/mcp", json={}, headers={"Host": "evil.example", "Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert answer.status_code == 421
    assert CALLBACK.startswith("https://claude.ai")
