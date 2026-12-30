import base64
import hashlib
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
CALLBACK = "https://claude.ai/api/mcp/auth_callback"


async def register(web, redirect=CALLBACK, method="none", name="Claude"):
    return await web.post(
        "/register", json={"redirect_uris": [redirect], "client_name": name, "token_endpoint_auth_method": method}
    )


async def open_login(web, client_id, redirect=CALLBACK, **extra):
    query = {
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "code_challenge": CHALLENGE,
        "code_challenge_method": "S256", "state": "st&1", "resource": "https://mcp.example.com/mcp", **extra,
    }  # fmt: skip
    return await web.get("/authorize", params=query)


async def submit(web, login_url, agency="7", email="ann@example.com", password="right"):
    page = await web.get(login_url)
    sealed = unescape(re.search(r'name="request" value="([^"]+)"', page.text)[1])
    form = {"request": sealed, "agency": agency, "email": email, "password": password}
    return await web.post("/login", data=form, headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})


async def exchange(web, client, code, **extra):
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK, "code_verifier": VERIFIER,
            "client_id": client["client_id"], **extra}  # fmt: skip
    return await web.post("/token", data=form)


async def refresh(web, client, token):
    form = {"grant_type": "refresh_token", "refresh_token": token, "client_id": client["client_id"]}
    return await web.post("/token", data=form)


async def connect(web):
    """The whole sign-in; returns the registered client and its tokens."""
    client = (await register(web)).json()
    login = (await open_login(web, client["client_id"])).headers["location"]
    done = await submit(web, login)
    code = parse_qs(urlsplit(done.headers["location"]).query)["code"][0]
    return client, (await exchange(web, client, code)).json()


async def call(web, token, method, params=None):
    return await web.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        },
    )


async def tool(web, token, name, **arguments):
    result = (await call(web, token, "tools/call", {"name": name, "arguments": arguments})).json()["result"]
    if result.get("isError"):
        return result["content"][0]["text"]
    return result["structuredContent"]
