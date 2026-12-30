"""Settings, read once from environment variables (see README, "Settings")."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_REDIRECT_HOSTS = "claude.ai,claude.com,localhost,127.0.0.1"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


class ConfigError(Exception):
    """A setting is missing or wrong; the message says which one."""


@dataclass(frozen=True)
class Settings:
    api_url: str  # WorkProvider360 API, including /api
    public_url: str  # address of this server, without a slash at the end
    token_secret: str
    redirect_hosts: frozenset[str]
    app_key: str = ""  # shared with the WorkProvider360 API; empty = no assistant for the app
    groq_api_key: str = ""
    groq_model: str = DEFAULT_GROQ_MODEL
    chat_agencies: frozenset[int] = frozenset()  # agencies whose data may go to Groq

    @property
    def mcp_url(self) -> str:
        return f"{self.public_url}/mcp"

    @property
    def host(self) -> str:
        return urlsplit(self.public_url).netloc


def _url(name: str, value: str) -> str:
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if not value or not parts.hostname:
        raise ConfigError(f"Set {name} to a full address, for example https://example.com.")
    if parts.scheme != "https" and parts.hostname not in LOCAL_HOSTS:
        raise ConfigError(f"{name} must start with https://.")
    return value


def load(env: Mapping[str, str] = os.environ) -> Settings:
    secret = env.get("TOKEN_SECRET", "").strip()
    if len(secret) < 32:
        raise ConfigError("Set TOKEN_SECRET to a random text of at least 32 characters.")
    # Render tells every web service its own address in RENDER_EXTERNAL_URL.
    public_url = env.get("PUBLIC_URL") or env.get("RENDER_EXTERNAL_URL", "")
    hosts = env.get("ALLOWED_REDIRECT_HOSTS") or DEFAULT_REDIRECT_HOSTS
    agencies = [a.strip() for a in env.get("CHAT_AGENCY_IDS", "").split(",") if a.strip()]
    if not all(a.isascii() and a.isdigit() for a in agencies):
        raise ConfigError("Set CHAT_AGENCY_IDS to Agency IDs with commas between them, for example 7,12.")
    app_key = env.get("APP_KEY", "").strip()
    if app_key and len(app_key) < 32:
        raise ConfigError("Set APP_KEY to a random text of at least 32 characters.")
    return Settings(
        api_url=_url("WP360_API_URL", env.get("WP360_API_URL", "")),
        public_url=_url("PUBLIC_URL", public_url),
        token_secret=secret,
        redirect_hosts=frozenset(h.strip().lower() for h in hosts.split(",") if h.strip()),
        app_key=app_key,
        groq_api_key=env.get("GROQ_API_KEY", "").strip(),
        groq_model=env.get("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL,
        chat_agencies=frozenset(int(a) for a in agencies),
    )
