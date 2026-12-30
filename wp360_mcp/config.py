"""Settings, read once from environment variables (see README, "Settings")."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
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
    monitoring_db: dict[str, Any] | None = field(default=None, repr=False)  # for pymssql.connect; None = not saved
    log_enabled: bool = False  # ISLOGENABLED; False = nothing is saved in the monitoring database
    logs_password: str = field(default="", repr=False)  # empty = there is no log page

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


# The names SQL Server connection strings use for what pymssql needs.
_DB_NAMES = {
    "server": "server", "data source": "server", "address": "server",
    "database": "database", "initial catalog": "database",
    "user id": "user", "uid": "user", "user": "user",
    "password": "password", "pwd": "password",
}  # fmt: skip
_DB_PART = re.compile(r"""\s*([^=;]+?)\s*=\s*("(?:[^"]|"")*"|'(?:[^']|'')*'|[^;]*)\s*(?:;|$)""")


def _database(text: str) -> dict[str, Any] | None:
    """Reads the connection string that the API has in MonitoringDb:ConnectionString."""
    if not text.strip():
        return None
    found: dict[str, Any] = {}
    for name, value in _DB_PART.findall(text):
        if name.lower() in _DB_NAMES:
            quote = value[:1]
            value = value[1:-1].replace(quote * 2, quote) if quote in ("'", '"') else value.strip()
            found[_DB_NAMES[name.lower()]] = value
    if set(found) != {"server", "database", "user", "password"} or not all(found.values()):
        raise ConfigError("Set MONITORING_DB to the whole MonitoringDb:ConnectionString of the API.")
    host, _, port = found["server"].removeprefix("tcp:").partition(",")
    return {**found, "server": host.strip(), **({"port": port.strip()} if port else {})}


def load(env: Mapping[str, str] = os.environ) -> Settings:
    secret = env.get("JWT_SECRET", "").strip()
    if len(secret.encode()) < 64:
        raise ConfigError("Set JWT_SECRET to the Jwt:SigningKey of the WorkProvider360 API (at least 64 characters).")
    agencies = [a.strip() for a in env.get("CHAT_AGENCY_IDS", "").split(",") if a.strip()]
    if not all(a.isascii() and a.isdigit() for a in agencies):
        raise ConfigError("Set CHAT_AGENCY_IDS to Agency IDs with commas between them, for example 7,12.")
    # In any case: Linux sees "islogenabled" and "ISLOGENABLED" as two names.
    log_enabled = next((v.strip() for k, v in env.items() if k.upper() == "ISLOGENABLED"), "") or "0"
    if log_enabled not in ("0", "1"):
        raise ConfigError("Set ISLOGENABLED to 1 (save the log in the monitoring database) or 0 (do not save it).")
    logs_password = env.get("LOGS_PASSWORD", "").strip()
    if logs_password and len(logs_password) < 16:
        raise ConfigError("Set LOGS_PASSWORD to at least 16 characters: the log page shows client data.")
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
        monitoring_db=_database(env.get("MONITORING_DB", "")),
        log_enabled=log_enabled == "1",
        logs_password=logs_password,
    )
