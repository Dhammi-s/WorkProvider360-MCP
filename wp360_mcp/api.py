"""Calls to the WorkProvider360 API. Data is only ever read."""

from typing import Any

import httpx2

from .log import step


class ApiError(Exception):
    """A refusal or failure, with a text that can be shown to the user."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status  # 0 = the API could not be reached


class Wp360Api:
    def __init__(self, base_url: str, transport: httpx2.AsyncBaseTransport | None = None):
        self._http = httpx2.AsyncClient(
            base_url=base_url, timeout=httpx2.Timeout(60, connect=15), transport=transport, follow_redirects=False
        )

    async def get(self, access_token: str, path: str, params: dict[str, Any] | None = None) -> Any:
        query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        request = self._http.build_request("GET", path, params=query, headers={"Authorization": f"Bearer {access_token}"})
        with step("API", f"GET {request.url}", query) as line:
            try:
                response = await self._http.send(request)
            except httpx2.HTTPError:
                raise ApiError("WorkProvider360 cannot be reached right now. Try again in a moment.") from None
            line.StatusCode, line.Output = response.status_code, response.content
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
    if status == 401:
        return "The sign-in has expired. Sign in to WorkProvider360 again."
    if status == 403:
        return "Your WorkProvider360 role does not allow this."
    if status >= 500 and status != 503:
        return "WorkProvider360 reported an error. Try again in a moment."
    message = body.get("message") or body.get("title")
    return str(message) if message else f"WorkProvider360 refused the request (HTTP {status})."
