"""Append baseline security headers to every HTTP response.

The middleware never overrides headers a downstream handler has already set,
so an endpoint that needs a custom CSP or X-Frame-Options can opt out by
setting its own value.
"""

from __future__ import annotations

import re

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tripl.config import settings
from tripl.context import current_org
from tripl.middleware.app_path import app_path
from tripl.middleware.org_context import ORG_SCOPE_STATE_KEY
from tripl.services.orgs import org_storage_csp

#: Where GCS signed and public photo URLs point.
GCS_IMAGE_ORIGIN = "https://storage.googleapis.com"
_IMG_SRC = "img-src 'self' data: blob:"
#: The organization an SPA or API URL names (``/o/{org}/...``, ``/api/v1/orgs/{org}/...``).
_ORG_IN_PATH = re.compile(r"^/(?:o|api/v1/orgs)/([^/]+)(?:/|$)")

# Applied when serve_frontend is true and content_security_policy is empty.
# Allows inline styles for Radix/Tailwind/Recharts/CodeMirror while keeping
# scripts same-origin.
_DEFAULT_SPA_CSP = (
    "default-src 'self'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; "
    "connect-src 'self'; frame-src https://www.figma.com https://embed.figma.com; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


def build_security_headers(*, gcs_images: bool = False) -> dict[str, str]:
    """Return baseline security headers from current settings, or ``{}`` if disabled.

    A response sent from outside :class:`SecurityHeadersMiddleware` must attach
    these itself, as the unhandled-exception 500 handler and
    ``NulPathMiddleware`` do. ``gcs_images`` admits GCS photo URLs in the default
    CSP for an organization with its own bucket.
    """
    if not settings.security_headers_enabled:
        return {}
    headers = {
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "strict-origin-when-cross-origin",
        # No camera, microphone, geolocation, payment APIs.
        "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
    }
    csp = settings.content_security_policy or (_DEFAULT_SPA_CSP if settings.serve_frontend else "")
    if not settings.content_security_policy and (
        settings.photo_storage_backend == "gcs" or gcs_images
    ):
        csp = csp.replace(_IMG_SRC, f"{_IMG_SRC} {GCS_IMAGE_ORIGIN}")
    if csp:
        headers["content-security-policy"] = csp
    if settings.hsts_enabled:
        headers["strict-transport-security"] = (
            f"max-age={settings.hsts_max_age_seconds}; includeSubDomains"
        )
    return headers


def _encoded(headers: dict[str, str]) -> list[tuple[bytes, bytes]]:
    return [(k.encode(), v.encode()) for k, v in headers.items()]


def wants_gcs_images(scope: Scope) -> bool:
    """Return whether this response's CSP must allow GCS photo URLs.

    API responses check the bound or URL organization. SPA documents allow GCS
    if any organization uses it because client-side navigation switches
    organizations without reloading the document.
    """
    path = app_path(scope)
    if not path.startswith("/api/"):
        return org_storage_csp.any_org_uses_gcs()
    bound = current_org()
    if bound is not None:
        return org_storage_csp.org_uses_gcs(org_id=bound.id)
    state = scope.get("state")
    slug = state.get(ORG_SCOPE_STATE_KEY) if isinstance(state, dict) else None
    if not isinstance(slug, str):
        match = _ORG_IN_PATH.match(path)
        slug = match.group(1) if match else None
    return slug is not None and org_storage_csp.org_uses_gcs(slug=slug)


class SecurityHeadersMiddleware:
    """Inject security headers into every ``http.response.start`` message."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        # Encode settings-derived headers once. Keep a second variant when GCS
        # photo URLs depend on the request's organization; skip per-request
        # checks when both variants match.
        self._headers = _encoded(build_security_headers())
        self._gcs_headers = _encoded(build_security_headers(gcs_images=True))
        self._per_org = self._headers != self._gcs_headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self._per_org:
            await org_storage_csp.refresh_if_stale()

        # An API response carries one user's data (or an error about it): a
        # shared cache or a browser's back/forward cache must not keep it.
        # Endpoints that choose their own policy (photo bytes, the SSE stream)
        # keep it.
        is_api = app_path(scope).startswith("/api/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                # Decided at response time: the auth dependency has bound the
                # request's organization by then.
                chosen = (
                    self._gcs_headers
                    if self._per_org and wants_gcs_images(scope)
                    else self._headers
                )
                existing = message.get("headers") or []
                existing_names = {name.lower() for name, _ in existing}
                merged = list(existing)
                if is_api and b"cache-control" not in existing_names:
                    merged.append((b"cache-control", b"no-store"))
                for name, value in chosen:
                    if name not in existing_names:
                        merged.append((name, value))
                message["headers"] = merged
            await send(message)

        await self.app(scope, receive, send_with_headers)
