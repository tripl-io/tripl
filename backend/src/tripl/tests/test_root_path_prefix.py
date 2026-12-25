"""Checks anchored at ``/api`` hold when the app is served under ``--root-path``."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from brotli_asgi import BrotliMiddleware
from fastapi import FastAPI, Request

from tripl import extensions
from tripl.config import settings
from tripl.middleware.app_path import app_path
from tripl.middleware.body_limit import BodyLimitMiddleware
from tripl.middleware.security_headers import SecurityHeadersMiddleware

_MIB = 1024 * 1024
_PHOTOS = "/api/v1/projects/demo/events/e1/photos"
_ROOTS = ["", "/tripl", "/a/b"]


@pytest.mark.parametrize(
    ("root_path", "path", "expected"),
    [
        ("", "/api/v1/x", "/api/v1/x"),
        ("/tripl", "/tripl/api/v1/x", "/api/v1/x"),
        ("/tripl", "/api/v1/x", "/api/v1/x"),
    ],
)
def test_the_prefix_is_stripped_only_where_the_path_carries_it(
    root_path: str, path: str, expected: str
) -> None:
    assert app_path({"root_path": root_path, "path": path}) == expected


def _client(app: FastAPI, root_path: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, root_path=root_path)
    return httpx.AsyncClient(transport=transport, base_url=f"http://test{root_path}")


@pytest.mark.parametrize("root_path", _ROOTS)
async def test_a_photo_upload_gets_the_photo_limit(
    monkeypatch: pytest.MonkeyPatch, root_path: str
) -> None:
    monkeypatch.setattr(settings, "max_request_body_mb", 1)
    app = FastAPI()

    @app.post(_PHOTOS)
    async def photo(request: Request) -> int:
        return len(await request.body())

    app.add_middleware(BodyLimitMiddleware)
    async with _client(app, root_path) as client:
        resp = await client.post(_PHOTOS, content=b"x" * (2 * _MIB))
    assert resp.status_code == 200


@pytest.mark.parametrize("root_path", _ROOTS)
async def test_an_api_answer_is_not_cacheable(root_path: str) -> None:
    app = FastAPI()

    @app.get("/api/v1/thing")
    async def thing() -> int:
        return 1

    app.add_middleware(SecurityHeadersMiddleware)
    async with _client(app, root_path) as client:
        resp = await client.get("/api/v1/thing")
    assert resp.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("root_path", _ROOTS)
async def test_an_extension_is_asked_about_its_own_path(
    monkeypatch: pytest.MonkeyPatch, root_path: str
) -> None:
    monkeypatch.setattr(settings, "max_request_body_mb", 1)
    asked: list[str] = []

    def _error_response(path: str, *_args: Any) -> None:
        asked.append(path)

    monkeypatch.setattr(extensions, "error_response", _error_response)
    app = FastAPI()
    app.add_middleware(BodyLimitMiddleware)
    async with _client(app, root_path) as client:
        resp = await client.post("/scim/v2/acme/Users", content=b"x" * (2 * _MIB))
    assert resp.status_code == 413
    assert asked == ["/scim/v2/acme/Users"]


@pytest.mark.parametrize("root_path", _ROOTS)
def test_the_event_stream_is_never_compressed(root_path: str) -> None:
    from tripl.main import app

    [brotli] = [m for m in app.user_middleware if m.cls is BrotliMiddleware]

    async def inner(_scope: Any, _receive: Any, _send: Any) -> None:
        return None

    instance: Any = brotli.cls(inner, **brotli.kwargs)
    excluded = instance._is_handler_excluded
    assert excluded({"path": f"{root_path}/api/v1/projects/p/events/stream"})
    assert not excluded({"path": f"{root_path}/api/v1/projects/p/events"})
