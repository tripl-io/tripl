"""Cache-Control for the served SPA build.

Regression cover for the intermittent post-deploy 404s: without explicit
freshness on index.html a browser invents its own, keeps running the old shell,
and requests content-hashed chunks the new build no longer has.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import brotli
import pytest
from brotli_asgi import BrotliMiddleware
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.types import Receive, Scope, Send

from tripl.config import settings
from tripl.middleware.static_cache import StaticCacheMiddleware


def _app_returning(content_type: bytes, extra_headers: list[tuple[bytes, bytes]] | None = None):
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", content_type), *(extra_headers or [])],
            }
        )
        await send({"type": "http.response.body", "body": b"x"})

    return StaticCacheMiddleware(app)


async def _get(app: object, path: str) -> dict[str, str]:
    transport = ASGITransport(app=app)  # type: ignore[arg-type]
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)
    return {k.lower(): v for k, v in response.headers.items()}


@pytest.fixture(autouse=True)
def _serving_frontend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "serve_frontend", True)


@pytest.mark.asyncio
async def test_index_html_must_be_revalidated() -> None:
    """The shell names the chunk files, so a stale copy is what breaks a deploy."""
    headers = await _get(_app_returning(b"text/html; charset=utf-8"), "/")

    assert headers["cache-control"] == "no-cache"


@pytest.mark.asyncio
async def test_deep_link_fallback_is_also_revalidated() -> None:
    """A deep link is answered with index.html, so the path alone cannot classify it."""
    headers = await _get(_app_returning(b"text/html; charset=utf-8"), "/p/acme/events")

    assert headers["cache-control"] == "no-cache"


@pytest.mark.asyncio
async def test_hashed_assets_are_immutable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The filename carries a content hash, so the URL can never change meaning."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "EventsPage-B95qoXx.js").write_bytes(b"x")
    monkeypatch.setattr(settings, "frontend_dist_dir", str(tmp_path))

    headers = await _get(_app_returning(b"text/javascript"), "/assets/EventsPage-B95qoXx.js")

    assert headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.asyncio
async def test_api_responses_are_left_alone() -> None:
    """Caching an API response is the endpoint's business, not this middleware's."""
    headers = await _get(_app_returning(b"application/json"), "/api/v1/projects")

    assert "cache-control" not in headers


@pytest.mark.asyncio
async def test_an_explicit_cache_control_is_never_overwritten() -> None:
    app = _app_returning(b"text/html", [(b"cache-control", b"private, max-age=60")])

    headers = await _get(app, "/")

    assert headers["cache-control"] == "private, max-age=60"


@pytest.mark.asyncio
async def test_noop_when_the_api_does_not_serve_the_frontend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a separate static tier the headers are that tier's responsibility."""
    monkeypatch.setattr(settings, "serve_frontend", False)

    headers = await _get(_app_returning(b"text/html"), "/")

    assert "cache-control" not in headers


# Larger than the compression threshold, so the outer middleware would act on it.
_SOURCE = b"console.log('tripl');\n" * 200


def _built_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A build as Vite leaves it, behind the same two middlewares as the real app."""
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>tripl SPA</title>")
    (assets / "app.js").write_bytes(_SOURCE)
    # Different payloads, so a response shows which file it came from.
    (assets / "app.js.br").write_bytes(brotli.compress(_SOURCE + b"//br"))
    (assets / "app.js.gz").write_bytes(gzip.compress(_SOURCE + b"//gz"))
    (assets / "gz-only.css").write_bytes(_SOURCE)
    (assets / "gz-only.css.gz").write_bytes(gzip.compress(_SOURCE + b"//gz"))
    (assets / "plain.js").write_bytes(_SOURCE)
    monkeypatch.setattr(settings, "frontend_dist_dir", str(dist))

    app = FastAPI()
    app.frontend("/", directory=str(dist), fallback="index.html")
    app.add_middleware(StaticCacheMiddleware)
    app.add_middleware(BrotliMiddleware, quality=4, minimum_size=1024)
    return TestClient(app)


@pytest.mark.parametrize(
    ("url", "accept", "encoding", "body"),
    [
        ("/assets/app.js", "gzip, deflate, br", "br", _SOURCE + b"//br"),
        ("/assets/app.js", "gzip", "gzip", _SOURCE + b"//gz"),
        ("/assets/app.js", "br;q=0, gzip", "gzip", _SOURCE + b"//gz"),
        ("/assets/app.js", "identity", None, _SOURCE),
        ("/assets/gz-only.css", "gzip, br", "gzip", _SOURCE + b"//gz"),
        # No copy for this encoding: compressed on the way out, as before.
        ("/assets/plain.js", "br", "br", _SOURCE),
        ("/assets/plain.js", "identity", None, _SOURCE),
    ],
)
def test_an_asset_is_answered_with_the_precompressed_copy_the_client_accepts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    accept: str,
    encoding: str | None,
    body: bytes,
) -> None:
    client = _built_app(tmp_path, monkeypatch)

    response = client.get(url, headers={"accept-encoding": accept})

    assert response.status_code == 200
    assert response.headers.get("content-encoding") == encoding
    assert response.content == body  # httpx has already decoded it
    expected_type = "text/css" if url.endswith(".css") else "text/javascript"
    assert response.headers["content-type"].startswith(expected_type)
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    if "plain" not in url:
        assert response.headers["vary"] == "Accept-Encoding"


def test_a_precompressed_asset_revalidates_to_304(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _built_app(tmp_path, monkeypatch)
    etag = client.get("/assets/app.js", headers={"accept-encoding": "br"}).headers["etag"]

    response = client.get(
        "/assets/app.js", headers={"accept-encoding": "br", "if-none-match": etag}
    )

    assert response.status_code == 304
    assert "content-encoding" not in response.headers
    assert response.headers["vary"] == "Accept-Encoding"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize(
    ("method", "url", "status"),
    [
        ("GET", "/assets/EventsPage-gone.js", 404),
        ("HEAD", "/assets/EventsPage-gone.js", 404),
        ("POST", "/assets/app.js", 405),
        ("GET", "/assets/%2e%2e/%2e%2e/secret", 404),
        ("GET", "/assets/a%00b.js", 404),
    ],
)
def test_a_failed_asset_request_is_never_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, url: str, status: int
) -> None:
    """A chunk that is missing now can exist again after a rollback or on another replica."""
    client = _built_app(tmp_path, monkeypatch)

    response = client.request(method, url, headers={"accept": "*/*"})

    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"


def test_the_shell_answering_a_missing_asset_is_not_cached_as_that_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _built_app(tmp_path, monkeypatch)

    response = client.get("/assets/EventsPage-gone.js", headers={"accept": "text/html"})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_revalidating_the_shell_at_a_missing_asset_does_not_make_it_immutable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache updates the stored shell with the headers of the 304."""
    client = _built_app(tmp_path, monkeypatch)
    url = "/assets/EventsPage-gone.js"
    etag = client.get(url, headers={"accept": "text/html"}).headers["etag"]

    response = client.get(url, headers={"accept": "text/html", "if-none-match": etag})

    assert response.status_code == 304
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("accept", ["text/html", "*/*"])
@pytest.mark.parametrize("url", ["/assets/app.js/", "/assets/app.js/.", "/assets//app.js"])
def test_a_non_canonical_asset_url_is_answered_with_that_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, accept: str
) -> None:
    client = _built_app(tmp_path, monkeypatch)

    response = client.get(url, headers={"accept": accept, "accept-encoding": "br"})

    assert response.status_code == 200
    assert response.headers["content-encoding"] == "br"
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.content == _SOURCE + b"//br"


@pytest.mark.parametrize(
    ("ranges", "content_type"),
    [("bytes=0-9", "text/javascript"), ("bytes=0-9,100-109", "multipart/byteranges; boundary=")],
)
def test_a_range_of_an_asset_is_cut_from_the_uncompressed_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ranges: str, content_type: str
) -> None:
    client = _built_app(tmp_path, monkeypatch)

    response = client.get("/assets/app.js", headers={"accept-encoding": "br", "range": ranges})

    # The outer middleware may compress the multipart body, which httpx undoes.
    assert response.status_code == 206
    assert response.headers["content-type"].startswith(content_type)
    assert _SOURCE[:10] in response.content
