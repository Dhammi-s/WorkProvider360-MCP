"""Builds the web application: /api/ask for the app, /mcp for other assistants, /health, and the log page on /."""

import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio.to_thread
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
from .log import LogStore, RequestLog, step
from .log_page import LogPage
from .tools import INSTRUCTIONS, register_tools


class LoggingServer(MCPServer):
    """Logs every tool call, from the app and from other assistants."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        with step("Tool", name, arguments) as line:
            result = await super().call_tool(name, arguments, context)
            line.Output = getattr(result, "structured_content", None)
            return result


def create_app(settings: config.Settings, transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """`transport` lets the tests answer in place of the WorkProvider360 API and Groq."""
    tokens = ProjectTokens(settings)
    server = LoggingServer(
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

    store = LogStore(settings.monitoring_db, settings.log_enabled)
    if settings.logs_password:  # without a password the page does not exist
        server.custom_route("/", methods=["GET"])(LogPage(settings, store, transport).show)

    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[settings.host], allowed_origins=[settings.public_url]
        ),
    )
    app.add_middleware(RequestLog, store=store, read_user=tokens.read, public_url=settings.public_url)
    run = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[Any]:
        store.start()
        try:
            async with run(app) as state:
                yield state
        finally:
            await anyio.to_thread.run_sync(store.stop)

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    import os

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # it would log the names people search for
    try:
        settings = config.load()
    except config.ConfigError as e:
        sys.exit(f"WorkProvider360 MCP cannot start. {e}")
    uvicorn.run(create_app(settings), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), access_log=False)
