"""The sign-in page people see when they connect an assistant."""

import html
import time
from collections import deque

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .api import ApiError
from .auth import Wp360OAuth

MAX_TRIES = 10
TRY_WINDOW_SECONDS = 10 * 60

_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # No form-action: browsers would also apply it to the redirect back to the assistant.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
}

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to WorkProvider360</title><style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:#f8fafc;color:#0f172a;
font:16px/1.5 system-ui,sans-serif}}
main{{width:100%;max-width:400px;background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:28px}}
h1{{font-size:20px;margin:0 0 8px}}p{{margin:0 0 16px;color:#475569;font-size:14px}}
label{{display:block;font-size:14px;font-weight:600;margin:0 0 14px}}
input{{display:block;width:100%;margin-top:4px;padding:10px;border:1px solid #94a3b8;border-radius:8px;font:inherit}}
input:focus-visible,button:focus-visible{{outline:3px solid #a5b4fc;outline-offset:1px}}
button{{width:100%;padding:11px;border:0;border-radius:8px;background:#4f46e5;color:#fff;font:inherit;font-weight:600;
cursor:pointer}}
.error{{background:#fef2f2;color:#b91c1c;border-radius:8px;padding:10px 12px}}
</style></head><body><main>{body}</main></body></html>"""

_FORM = """<h1>Sign in to WorkProvider360</h1>
<p><strong>{client}</strong> ({host}) will be able to read the agency data that you can see. It cannot change anything.
Continue only if you started this yourself.</p>
{error}<form method="post"><input type="hidden" name="request" value="{request}">
<label>Agency ID or web address<input name="agency" value="{agency}" required maxlength="200" autocomplete="organization"></label>
<label>Email<input name="email" type="email" value="{email}" required maxlength="256" autocomplete="username"></label>
<label>Password<input name="password" type="password" required maxlength="256" autocomplete="current-password"></label>
<button type="submit">Sign in and allow</button></form>"""

_EXPIRED = """<h1>This sign-in has expired</h1><p>Go back to your assistant and connect WorkProvider360 again.</p>"""


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body), status, _HEADERS)


class LoginPage:
    def __init__(self, oauth: Wp360OAuth):
        self._oauth = oauth
        self._tries: dict[str, deque[float]] = {}

    async def show(self, request: Request) -> Response:
        return self._form(request.query_params.get("request", ""))

    async def submit(self, request: Request) -> Response:
        form = {k: v for k, v in (await request.form(max_files=0)).items() if isinstance(v, str)}
        sealed = form.get("request", "")
        sign_in = self._oauth.sign_in_request(sealed)
        if sign_in is None:
            return _page(_EXPIRED, 400)
        account = f"{form.get('agency', '')}|{form.get('email', '')}".strip().lower()
        if self._too_many(account):
            return self._form(sealed, form, "Too many tries. Wait 10 minutes and try again.", 429)
        try:
            target = await self._oauth.sign_in(
                sign_in, form.get("agency", ""), form.get("email", ""), form.get("password", ""), client_ip(request)
            )
        except ApiError as e:
            return self._form(sealed, form, e.message, 503 if e.is_outage else 400)
        self._tries.pop(account, None)
        return RedirectResponse(target, 303, _HEADERS)

    def _form(self, sealed: str, form: dict[str, str] | None = None, error: str = "", status: int = 200) -> Response:
        sign_in = self._oauth.sign_in_request(sealed)
        if sign_in is None:
            return _page(_EXPIRED, 400)
        form = form or {}
        return _page(
            _FORM.format(
                client=html.escape(sign_in.client_name),
                host=html.escape(sign_in.redirect_host),
                request=html.escape(sealed),
                agency=html.escape(form.get("agency", "")),
                email=html.escape(form.get("email", "")),
                error=f'<p class="error" role="alert">{html.escape(error)}</p>' if error else "",
            ),
            status,
        )

    def _too_many(self, account: str) -> bool:
        """WorkProvider360 locks accounts after failed tries, but never a Super Admin."""
        now = time.monotonic()
        self._tries = {k: t for k, t in self._tries.items() if t[-1] > now - TRY_WINDOW_SECONDS}
        tries = self._tries.setdefault(account, deque(maxlen=MAX_TRIES))
        if len(tries) == MAX_TRIES and tries[0] > now - TRY_WINDOW_SECONDS:
            return True
        tries.append(now)
        return False


def client_ip(request: Request) -> str | None:
    """For the agency's security log only (a visitor can fake it), read the same way as the API does."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else None)
