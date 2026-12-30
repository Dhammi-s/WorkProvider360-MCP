"""Settings, read once from environment variables (see README, "Settings")."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


class ConfigError(Exception):
    """A setting is missing or wrong; the message says which one."""


@dataclass(frozen=True)
class Settings:
    api_url: str  # WorkProvider360 API, including /api
    public_url: str  # address of this server, without a slash at the end
    jwt_secret: str  # the same key the API signs its access tokens with (Jwt:SigningKey)
    jwt_issuer: str = "SaaS.Api"
    jwt_audience: str = "SaaS.Client"
    groq_api_key: str = ""
    groq_model: str = DEFAULT_GROQ_MODEL
    agencies: frozenset[int] = frozenset()  # empty = every agency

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
    secret = env.get("JWT_SECRET", "").strip()
    if len(secret.encode()) < 64:
        raise ConfigError("Set JWT_SECRET to the Jwt:SigningKey of the WorkProvider360 API (at least 64 characters).")
    agencies = [a.strip() for a in env.get("CHAT_AGENCY_IDS", "").split(",") if a.strip()]
    if not all(a.isascii() and a.isdigit() for a in agencies):
        raise ConfigError("Set CHAT_AGENCY_IDS to Agency IDs with commas between them, for example 7,12.")
    # Render tells every web service its own address in RENDER_EXTERNAL_URL.
    public_url = env.get("PUBLIC_URL") or env.get("RENDER_EXTERNAL_URL", "")
    return Settings(
        api_url=_url("WP360_API_URL", env.get("WP360_API_URL", "")),
        public_url=_url("PUBLIC_URL", public_url),
        jwt_secret=secret,
        jwt_issuer=env.get("JWT_ISSUER", "").strip() or Settings.jwt_issuer,
        jwt_audience=env.get("JWT_AUDIENCE", "").strip() or Settings.jwt_audience,
        groq_api_key=env.get("GROQ_API_KEY", "").strip(),
        groq_model=env.get("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL,
        agencies=frozenset(int(a) for a in agencies),
    )
