"""Calls to the WorkProvider360 API. Data is only ever read; sign-in and token refresh are the only POSTs."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx2


class ApiError(Exception):
    """A refusal or failure, with a text that can be shown to the user."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status  # 0 = the API could not be reached

    @property
    def is_outage(self) -> bool:
        return self.status == 0 or self.status == 429 or self.status >= 500


@dataclass(frozen=True)
class Session:
    """One signed-in WorkProvider360 user."""

    access_token: str
    refresh_token: str
    expires_at: int
    agency_id: int
    user_id: int
    role_id: int

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Session":
        expires = datetime.fromisoformat(data["accessTokenExpiresOn"])
        if expires.tzinfo is None:  # the API sends UTC, sometimes without the Z
            expires = expires.replace(tzinfo=timezone.utc)
        return cls(
            access_token=data["accessToken"],
            refresh_token=data["refreshToken"],
            expires_at=int(expires.timestamp()),
            agency_id=data["agencyId"],
            user_id=data["userId"],
            role_id=data["roleId"],
        )


def tenant_headers(agency: str) -> dict[str, str]:
    """The agency as an Agency ID or a web address, like the sign-in of the Android app."""
    agency = agency.strip()
    if agency.isascii() and agency.isdigit():
        return {"X-Tenant-Id": agency}
    host = agency.lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not host or not all(c.isascii() and (c.isalnum() or c in ".-:") for c in host):
        raise ApiError("Enter your Agency ID or the web address of your agency.", 400)
    return {"X-Tenant-Domain": host}


class Wp360Api:
    def __init__(self, base_url: str, transport: httpx2.AsyncBaseTransport | None = None):
        self._http = httpx2.AsyncClient(
            base_url=base_url, timeout=httpx2.Timeout(60, connect=15), transport=transport, follow_redirects=False
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def login(self, agency: str, email: str, password: str, client_ip: str | None = None) -> Session:
        headers = tenant_headers(agency)
        if client_ip:
            headers["X-Forwarded-For"] = client_ip  # so the agency's security log shows the person, not this server
        data = await self._send("POST", "/auth/login", headers=headers, json={"email": email.strip(), "password": password})
        return Session.from_json(data)

    async def refresh(self, agency_id: int, access_token: str, refresh_token: str) -> Session:
        body = {"accessToken": access_token, "refreshToken": refresh_token}
        data = await self._send("POST", "/auth/refresh-token", headers={"X-Tenant-Id": str(agency_id)}, json=body)
        return Session.from_json(data)

    async def get(self, access_token: str, path: str, params: dict[str, Any] | None = None) -> Any:
        query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        return await self._send("GET", path, headers={"Authorization": f"Bearer {access_token}"}, params=query)

    async def _send(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx2.HTTPError:
            raise ApiError("WorkProvider360 cannot be reached right now. Try again in a moment.") from None
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = {}
        if response.is_success and body.get("success") is not False and "data" in body:
            return body["data"]
        raise ApiError(_refusal(response.status_code, body), response.status_code)


def _refusal(status: int, body: dict[str, Any]) -> str:
    if status == 401 and not body.get("message"):
        return "The sign-in has expired. Connect WorkProvider360 again."
    if status == 403:
        return "Your WorkProvider360 role does not allow this."
    if status >= 500 and status != 503:
        return "WorkProvider360 reported an error. Try again in a moment."
    message = body.get("message") or body.get("title")
    return str(message) if message else f"WorkProvider360 refused the request (HTTP {status})."
