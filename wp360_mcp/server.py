"""Builds the web application: /api/ask for the app, /mcp for other assistants, and /health."""

import logging
import sys

import httpx2
import uvicorn
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import __version__, config
from .api import Wp360Api
from .app_api import AppApi
from .auth import ProjectTokens
from .groq import Groq
from .tools import INSTRUCTIONS, register_tools


def create_app(settings: config.Settings, transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """`transport` lets the tests answer in place of the WorkProvider360 API and Groq."""
    tokens = ProjectTokens(settings)
    server = MCPServer(
        "WorkProvider360",
        title="WorkProvider360",
        instructions=INSTRUCTIONS,
        version=__version__,
        log_level=None,
        token_verifier=tokens,
        # No resource address: there is no sign-in here that other assistants could discover.
        auth=AuthSettings(issuer_url=AnyHttpUrl(settings.api_url), resource_server_url=None),
    )
    register_tools(server, Wp360Api(settings.api_url, transport))

    app_api = AppApi(settings, tokens, Groq(settings.groq_api_key, settings.groq_model, server, transport))
    server.custom_route("/api/ask", methods=["POST"])(app_api.ask)

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> Response:
        return JSONResponse({"status": "ok", "version": __version__})

    return server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[settings.host], allowed_origins=[settings.public_url]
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
    uvicorn.run(create_app(settings), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), access_log=False)
