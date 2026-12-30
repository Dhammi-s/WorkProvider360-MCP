"""Accepts the access tokens of the WorkProvider360 API. This server has no sign-in of its own.

The token is checked with the same rules as in the API (Program.cs, AddJwtBearer): key, HS512, issuer, audience and
time. Agency, user and role come only from the token. Data is then read with that same token, so the API checks it
again and applies the role and office of the user.
"""

import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier

from .config import Settings
from .log import note_failure

STAFF_ROLES = {1, 2, 3, 4}  # Super Admin, Admin, Manager, caregiver; not clients


class UserToken(AccessToken):
    agency_id: int
    user_id: int
    role_id: int


class ProjectTokens(TokenVerifier):
    def __init__(self, settings: Settings):
        self._settings = settings

    def read(self, token: str) -> UserToken | None:
        """The user of a genuine token, or None."""
        try:
            claims = jwt.decode(
                token,
                self._settings.jwt_secret,
                algorithms=["HS512"],
                issuer=self._settings.jwt_issuer,
                audience=self._settings.jwt_audience,  # training-portal tokens have another audience
                leeway=60,
                options={"require": ["exp", "iss", "aud"]},
            )
            return UserToken(
                token=token,
                client_id="workprovider360",
                scopes=[],
                expires_at=int(claims["exp"]) + 60,
                agency_id=int(claims["agency_id"]),
                user_id=int(claims["user_id"]),
                role_id=int(claims["role_id"]),
            )
        except (jwt.InvalidTokenError, KeyError, ValueError, TypeError) as e:
            note_failure(e)  # for example "Signature verification failed": JWT_SECRET is not the key of the API
            return None

    def allows(self, user: UserToken) -> bool:
        return user.role_id in STAFF_ROLES and (not self._settings.agencies or user.agency_id in self._settings.agencies)

    async def verify_token(self, token: str) -> UserToken | None:
        """For /mcp."""
        user = self.read(token)
        return user if user and self.allows(user) else None
