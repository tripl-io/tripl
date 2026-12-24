"""Cache-Control for the SPA the API serves itself.

``app.frontend()`` sets ``etag`` and ``last-modified`` but no ``Cache-Control``.
With no explicit freshness, RFC 9111 §4.2.2 lets a cache invent one — browsers
typically use ~10% of the document's age — so an ``index.html`` that had been
stable for a week stays "fresh" for hours after a deploy. The client then keeps
running the OLD document, whose ``<script>`` tags and lazy-import graph point at
content-hashed chunk names the new build no longer contains, and every
code-split route 404s. That is the intermittent "Failed to fetch dynamically
imported module" seen right after a release: it hits exactly the users whose
cached shell has not expired yet.

The split below is the standard pairing for a hashed build:

* ``/assets/*`` — the filename contains a content hash, so a given URL can never
  change meaning. Cache it as long as possible and never revalidate. Only when
  the build holds the file and it is served: an error or the shell stored that way
  would outlive the deploy that caused it.
* everything else the SPA serves (``index.html`` and the deep-link fallback) —
  must be revalidated every time, or a client cannot discover the new chunk
  names. ``no-cache`` still allows caching, it just forbids reuse without
  revalidation, and the existing ``etag`` makes the common answer a cheap 304.

Headers already set downstream are never overwritten, matching
``SecurityHeadersMiddleware``.

The build also writes ``.br`` and ``.gz`` copies next to its assets. A client that
accepts one gets that file as is, so the compression middleware outside this one
does not recompress the same bytes, at a lower quality, on every request.
"""

from __future__ import annotations

import mimetypes
import os
import posixpath

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tripl.config import settings

# One year, the maximum practically honoured, plus ``immutable`` so a reload
# does not trigger a revalidation storm. Safe only because Vite puts a content
# hash in every filename under /assets.
_IMMUTABLE = b"public, max-age=31536000, immutable"
# Not ``no-store``: the response may still be cached, it just has to be
# revalidated before reuse, which the ETag makes cheap.
_REVALIDATE = b"no-cache"

# For a failed asset request. A 404 during a rolling deploy or after a rollback
# must be asked for again, not remembered.
_NEVER_STORE = b"no-store"
# The statuses under which the client holds the asset itself.
_ASSET_SERVED = frozenset({200, 206, 304})

_ASSET_PREFIX = "/assets/"
# In order of preference: (Accept-Encoding token, file suffix).
_PRECOMPRESSED = (("br", ".br"), ("gzip", ".gz"))
# Paths owned by the API. The SPA is mounted at "/" with low priority so these
# resolve first anyway; listing them keeps this middleware from touching an API
# response whose caching is the endpoint's business.
_API_PREFIXES = ("/api/", "/docs", "/redoc", "/openapi.json")
_API_PATHS = frozenset({"/health", "/metrics"})


def _is_api_path(path: str) -> bool:
    return path in _API_PATHS or path.startswith(_API_PREFIXES)


def _accepted_encodings(header: str) -> set[str]:
    accepted: set[str] = set()
    for item in header.lower().split(","):
        token, _, params = item.partition(";")
        name, _, weight = params.partition("=")
        if name.strip() == "q":
            try:
                if float(weight) <= 0:
                    continue
            except ValueError:
                continue
        accepted.add(token.strip())
    return accepted


def _built_asset(path: str) -> tuple[str, str] | None:
    """The canonical URL path and the file of an asset the build holds, if any."""
    if not settings.frontend_dist_dir:
        return None
    # Normalised as StaticFiles does it, so a trailing slash or a dot segment
    # names the same file here as it does there.
    url_path = posixpath.normpath(path)
    if not url_path.startswith(_ASSET_PREFIX):
        return None
    root = os.path.realpath(os.path.join(settings.frontend_dist_dir, "assets"))
    try:
        file = os.path.realpath(os.path.join(root, url_path.removeprefix(_ASSET_PREFIX)))
        # The same containment StaticFiles applies, so a crafted path cannot
        # make this probe files outside the build.
        if os.path.commonpath([root, file]) != root or not os.path.isfile(file):
            return None
    except OSError, ValueError:
        # An unusable name (too long, NUL byte): StaticFiles answers it.
        return None
    return url_path, file


def _precompressed_variants(file: str) -> list[tuple[str, str]]:
    """The ``(encoding, suffix)`` copies the build holds next to an asset file."""
    return [
        (encoding, suffix) for encoding, suffix in _PRECOMPRESSED if os.path.isfile(file + suffix)
    ]


class StaticCacheMiddleware:
    """Set ``Cache-Control`` on the SPA build and serve its precompressed assets."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not settings.serve_frontend:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if _is_api_path(path):
            await self.app(scope, receive, send)
            return

        is_asset = path.startswith(_ASSET_PREFIX)

        encoding: str | None = None
        vary = False
        # Asked before the request, not read off the response: a 304 does not say
        # whether it revalidated the asset or the shell standing in for it.
        asset = _built_asset(path) if is_asset else None
        if asset is not None and scope.get("method") in ("GET", "HEAD"):
            url_path, file = asset
            variants = _precompressed_variants(file)
            if variants:
                request_headers = Headers(scope=scope)
                accepted = _accepted_encodings(request_headers.get("accept-encoding", ""))
                chosen = next((v for v in variants if v[0] in accepted), None)
                # A range counts in bytes of the asset, and a multipart answer
                # to several of them must keep its own content-type.
                if chosen is not None and "range" not in request_headers:
                    encoding, suffix = chosen
                    scope = {**scope, "path": url_path + suffix}
                # When neither is served but the client takes one of them, the
                # compression middleware compresses and adds Vary itself.
                vary = encoding is not None or not accepted & {"br", "gzip"}

        async def send_with_cache_control(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                names = {name.lower() for name, _ in headers}
                if b"cache-control" not in names:
                    value: bytes | None = None
                    # Content-type rather than path: a deep link such as
                    # /p/acme/events is answered with index.html, so the URL
                    # alone does not identify the SPA shell. A navigation to a
                    # missing asset gets that shell too.
                    content_type = next(
                        (v for name, v in headers if name.lower() == b"content-type"), b""
                    )
                    is_shell = content_type.startswith(b"text/html")
                    if is_asset and message["status"] not in _ASSET_SERVED:
                        value = _NEVER_STORE
                    elif asset is not None and not is_shell:
                        value = _IMMUTABLE
                    elif is_asset or is_shell:
                        value = _REVALIDATE
                    if value is not None:
                        headers.append((b"cache-control", value))
                        message["headers"] = headers
                if message["status"] in _ASSET_SERVED and (vary or encoding):
                    mutable = MutableHeaders(raw=headers)
                    # A 304 carries no representation headers.
                    if encoding is not None and message["status"] != 304:
                        mutable["content-encoding"] = encoding
                        # The type of the asset, not of the compressed file.
                        media_type = mimetypes.guess_type(file)[0]
                        if media_type is not None:
                            if media_type.startswith("text/"):
                                media_type += "; charset=utf-8"
                            mutable["content-type"] = media_type
                    if vary and "accept-encoding" not in mutable.get("vary", "").lower():
                        mutable.add_vary_header("Accept-Encoding")
                    message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_cache_control)
