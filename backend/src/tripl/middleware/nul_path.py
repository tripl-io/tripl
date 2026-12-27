"""Return 404 for any request path containing a NUL byte before routing.

Percent-decoded paths containing U+0000 match Starlette's ``{slug}`` convertor
and reach SQL queries, where PostgreSQL rejects NUL bytes in text parameters
with an error. Query parameters are guarded in ``schemas.text_filters``; this
middleware guards every route path (core and extension) in one place and
delegates to an extension's error format when present.
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from tripl import extensions
from tripl.middleware.app_path import app_path
from tripl.middleware.security_headers import build_security_headers

_DETAIL = "Not Found"


class NulPathMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or "\x00" not in scope["path"]:
            await self.app(scope, receive, send)
            return
        own = extensions.error_response(app_path(scope), "http", 404, _DETAIL)
        if own is None:
            own = JSONResponse({"detail": _DETAIL}, status_code=404)
        # Answered outside SecurityHeadersMiddleware, so attach baseline security
        # headers and no-store to both default and extension 404s without
        # overwriting headers the response already carries.
        for name, value in build_security_headers().items():
            own.headers.setdefault(name, value)
        own.headers.setdefault("cache-control", "no-store")
        await own(scope, receive, send)
