"""Builds the web application: MCP at /mcp, sign-in at /authorize, /token, /register and /login."""

import logging
import sys

import httpx2
import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import __version__, config
from .api import Wp360Api
from .auth import SCOPE, Wp360OAuth
from .chat import ChatPage
from .groq import Groq
from .login import LoginPage
from .tools import INSTRUCTIONS, register_tools


def create_app(settings: config.Settings, transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """`transport` lets the tests answer in place of the WorkProvider360 API and Groq."""
    api = Wp360Api(settings.api_url, transport)
    oauth = Wp360OAuth(settings, api)
    server = MCPServer(
        "WorkProvider360",
        title="WorkProvider360",
        instructions=INSTRUCTIONS,
        version=__version__,
        log_level=None,
        auth_server_provider=oauth,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.public_url),
            resource_server_url=AnyHttpUrl(settings.mcp_url),
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            validate_token_resource=True,
        ),
    )
    register_tools(server, api)

    login = LoginPage(oauth)
    server.custom_route("/login", methods=["GET"])(login.show)
    server.custom_route("/login", methods=["POST"])(login.submit)

    chat = ChatPage(settings, oauth, Groq(settings.groq_api_key, settings.groq_model, server, transport))
    server.custom_route("/", methods=["GET"])(chat.show)
    server.custom_route("/chat/signed-in", methods=["GET"])(chat.signed_in)
    server.custom_route("/chat/ask", methods=["POST"])(chat.ask)
    server.custom_route("/chat/sign-out", methods=["POST"])(chat.sign_out)

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> Response:
        return JSONResponse({"status": "ok", "version": __version__})

    return server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[settings.host], allowed_origins=[settings.public_url, "https://claude.ai", "https://claude.com"]
        ),
    )


def main() -> None:
    import os

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # it would log the names people search for
    try:
        settings = config.load()
    except config.ConfigError as e:
        sys.exit(f"WorkProvider360 MCP cannot start. {e}")
    # One process: sign-in codes are kept in memory. No access log: addresses contain sign-in data.
    uvicorn.run(create_app(settings), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), access_log=False)
