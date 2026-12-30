"""Sign-in for AI assistants (OAuth 2.1), backed by the WorkProvider360 login.

Nothing is stored on this server. The tokens given to the assistant are encrypted with TOKEN_SECRET and
contain the WorkProvider360 session of that user, so each call runs with that person's own role and office.
Only the short-lived sign-in codes are kept in memory, so run exactly one instance.
"""

import asyncio
import base64
import hashlib
import json
import secrets
import time
import zlib
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from starlette.exceptions import HTTPException

from .api import ApiError, Session, Wp360Api
from .config import LOCAL_HOSTS, Settings

SCOPE = "read"
STAFF_ROLES = {1, 2, 3, 4}  # Super Admin, Admin, Manager, caregiver; clients keep using their portal
SIGN_IN_SECONDS = 15 * 60
CODE_SECONDS = 2 * 60
REFRESH_SECONDS = 7 * 24 * 3600  # as long as a WorkProvider360 refresh token lives
REPLAY_SECONDS = 60
CHAT = "chat"  # client id of our own chat page; never a registered assistant


class Sealer:
    """Encrypts small JSON values. `kind` keeps one sort of token from being used as another."""

    def __init__(self, secret: str):
        self._fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))

    def seal(self, kind: str, data: dict[str, Any]) -> str:
        raw = json.dumps({"k": kind, **data}, separators=(",", ":")).encode()
        return self._fernet.encrypt(zlib.compress(raw)).decode().rstrip("=")

    def open(self, kind: str, sealed: str) -> dict[str, Any] | None:
        try:
            raw = self._fernet.decrypt(sealed + "=" * (-len(sealed) % 4))
            data = json.loads(zlib.decompress(raw))
        except (InvalidToken, ValueError, zlib.error):
            return None
        if data.pop("k", None) != kind or data.get("exp", float("inf")) < time.time():
            return None
        return data


@dataclass(frozen=True)
class SignInRequest:
    """What the login page needs to know about the assistant that asked for access."""

    client_name: str
    redirect_host: str
    data: dict[str, Any]


class Wp360AccessToken(AccessToken):
    session: str  # WorkProvider360 access token
    agency_id: int
    user_id: int


class Wp360RefreshToken(RefreshToken):
    session: str
    session_refresh: str
    agency_id: int


class Wp360AuthorizationCode(AuthorizationCode):
    session: Session


class Wp360OAuth(OAuthAuthorizationServerProvider[Wp360AuthorizationCode, Wp360RefreshToken, Wp360AccessToken]):
    def __init__(self, settings: Settings, api: Wp360Api):
        self._settings = settings
        self._api = api
        self._sealer = Sealer(settings.token_secret)
        self._codes: dict[str, Wp360AuthorizationCode] = {}
        self._replays: dict[str, tuple[float, asyncio.Task[Session]]] = {}

    # Assistants (OAuth clients) -------------------------------------------------------

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            self._check_redirect(uri)
        # The registration itself becomes the client id, so it survives a restart without a database.
        client_info.scope = SCOPE
        client_info.client_id = self._sealer.seal(
            "client",
            {
                "uris": [str(u) for u in client_info.redirect_uris or []],
                "auth": client_info.token_endpoint_auth_method,
                "grants": client_info.grant_types,
                "name": (client_info.client_name or "")[:80],
                "secret": client_info.client_secret,
            },
        )

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = self._sealer.open("client", client_id)
        if data is None:
            return None
        return OAuthClientInformationFull(
            client_id=client_id,
            client_secret=data["secret"],
            client_name=data["name"] or None,
            redirect_uris=[AnyUrl(u) for u in data["uris"]],
            token_endpoint_auth_method=data["auth"],
            grant_types=data["grants"],
            scope=SCOPE,
        )

    def _check_redirect(self, uri: AnyUrl) -> None:
        """Only known assistants may receive a sign-in; anything else could be a trap for passwords or data."""
        host = (uri.host or "").lower()
        if host not in self._settings.redirect_hosts or (uri.scheme != "https" and host not in LOCAL_HOSTS):
            raise RegistrationError("invalid_redirect_uri", f"Sign-in may not return to {host or uri}.")

    # Sign-in --------------------------------------------------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != self._settings.mcp_url:
            raise AuthorizeError("invalid_target", "Unknown resource.")
        try:
            self._check_redirect(params.redirect_uri)  # again: the allowed hosts may have changed since
        except RegistrationError as e:
            raise AuthorizeError("unauthorized_client", e.error_description) from None
        return self._login_url(
            {
                "client": client.client_id,
                "name": client.client_name or "",
                "state": params.state,
                "challenge": params.code_challenge,
                "uri": str(params.redirect_uri),
                "explicit": params.redirect_uri_provided_explicitly,
            }
        )

    def _login_url(self, data: dict[str, Any]) -> str:
        request = self._sealer.seal("sign-in", {**data, "exp": int(time.time()) + SIGN_IN_SECONDS})
        return f"{self._settings.public_url}/login?{urlencode({'request': request})}"

    def sign_in_request(self, sealed: str) -> SignInRequest | None:
        data = self._sealer.open("sign-in", sealed)
        if data is None:
            return None
        return SignInRequest(data["name"] or "An AI assistant", AnyUrl(data["uri"]).host or "", data)

    async def sign_in(
        self, request: SignInRequest, agency: str, email: str, password: str, client_ip: str | None
    ) -> str:
        """Checks the login with WorkProvider360 and returns the address that finishes the sign-in."""
        session = await self._api.login(agency, email, password, client_ip)
        if session.role_id not in STAFF_ROLES:
            raise ApiError("Only agency staff can connect an AI assistant.", 403)
        now = time.time()
        self._codes = {k: c for k, c in self._codes.items() if c.expires_at > now}
        code = secrets.token_urlsafe(32)
        self._codes[code] = Wp360AuthorizationCode(
            code=code,
            scopes=[SCOPE],
            expires_at=now + CODE_SECONDS,
            client_id=request.data["client"],
            code_challenge=request.data["challenge"],
            redirect_uri=AnyUrl(request.data["uri"]),
            redirect_uri_provided_explicitly=request.data["explicit"],
            resource=self._settings.mcp_url,
            subject=str(session.user_id),
            session=session,
        )
        return construct_redirect_uri(request.data["uri"], code=code, state=request.data["state"])

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> Wp360AuthorizationCode | None:
        return self._codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: Wp360AuthorizationCode
    ) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:  # a code works once
            raise TokenError("invalid_grant", "authorization code was already used")
        return self._issue(client.client_id, authorization_code.session)

    # Tokens ---------------------------------------------------------------------------

    def _issue(self, client_id: str, session: Session) -> OAuthToken:
        now = int(time.time())
        who = {"c": _digest(client_id), "a": session.agency_id, "u": session.user_id, "s": session.access_token}
        return OAuthToken(
            access_token=self._sealer.seal("access", {**who, "exp": session.expires_at}),
            refresh_token=self._sealer.seal("refresh", {**who, "r": session.refresh_token, "exp": now + REFRESH_SECONDS}),
            # A minute early, so the assistant renews before a call fails.
            expires_in=max(session.expires_at - now - 60, 1),
            scope=SCOPE,
        )

    async def load_access_token(self, token: str) -> Wp360AccessToken | None:
        data = self._sealer.open("access", token)
        if data is None:
            return None
        return Wp360AccessToken(
            token=token,
            client_id=data["c"],
            scopes=[SCOPE],
            expires_at=data["exp"],
            resource=self._settings.mcp_url,
            subject=f"{data['a']}:{data['u']}",
            session=data["s"],
            agency_id=data["a"],
            user_id=data["u"],
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> Wp360RefreshToken | None:
        data = self._sealer.open("refresh", refresh_token)
        if data is None or data["c"] != _digest(client.client_id):
            return None
        return Wp360RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=[SCOPE],
            expires_at=data["exp"],
            resource=self._settings.mcp_url,
            session=data["s"],
            session_refresh=data["r"],
            agency_id=data["a"],
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: Wp360RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        try:
            session = await self._renew(refresh_token.agency_id, refresh_token.session, refresh_token.session_refresh)
            return self._issue(client.client_id, session)
        except ApiError as e:
            if e.is_outage:  # not the fault of the token: keep the connection and let the assistant try again
                raise HTTPException(503, "WorkProvider360 cannot be reached right now.") from None
            raise TokenError("invalid_grant", "The WorkProvider360 sign-in has ended. Connect again.") from None

    async def _renew(self, agency_id: int, access_token: str, refresh_token: str) -> Session:
        """WorkProvider360 accepts a refresh token once. It may arrive twice (two calls at the same moment, or a
        lost answer), so the same session is given again for a minute instead of signing the user out."""
        now = time.time()
        self._replays = {k: v for k, v in self._replays.items() if v[0] > now}
        key = _digest(refresh_token)
        if key not in self._replays:
            task = asyncio.create_task(self._api.refresh(agency_id, access_token, refresh_token))
            self._replays[key] = (now + REPLAY_SECONDS, task)
        try:
            return await asyncio.shield(self._replays[key][1])
        except ApiError:
            self._replays.pop(key, None)
            raise

    # Our own chat page ----------------------------------------------------------------

    def chat_login_url(self, state: str) -> str:
        uri = f"{self._settings.public_url}/chat/signed-in"
        name = "WorkProvider360 chat"
        return self._login_url(
            {"client": CHAT, "name": name, "state": state, "challenge": "", "uri": uri, "explicit": True}
        )

    def redeem_chat_code(self, code: str) -> Session | None:
        found = self._codes.get(code)
        if found is None or found.client_id != CHAT or found.expires_at < time.time():
            return None
        return self._codes.pop(code).session

    def seal_chat(self, session: Session) -> str:
        return self._sealer.seal(CHAT, {"v": asdict(session), "exp": int(time.time()) + REFRESH_SECONDS})

    async def open_chat(self, sealed: str) -> Session | None:
        """The session of a chat cookie, renewed when it is about to expire."""
        data = self._sealer.open(CHAT, sealed)
        if data is None:
            return None
        session = Session(**data["v"])
        if session.expires_at > time.time() + 120:
            return session
        return await self._renew(session.agency_id, session.access_token, session.refresh_token)

    def chat_token(self, session: Session) -> Wp360AccessToken:
        return Wp360AccessToken(
            token="",
            client_id=CHAT,
            scopes=[SCOPE],
            session=session.access_token,
            agency_id=session.agency_id,
            user_id=session.user_id,
        )

    async def revoke_token(self, token: Wp360AccessToken | Wp360RefreshToken) -> None:
        """Not offered: the API can only end all sessions of a user, which would also sign them out of the web."""


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:32]
