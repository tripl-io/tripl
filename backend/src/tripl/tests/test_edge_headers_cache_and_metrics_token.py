"""Cache-Control on API responses and the optional /metrics bearer token."""

from __future__ import annotations

import importlib.util
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.types import Receive, Scope, Send

from tripl.config import settings
from tripl.middleware.security_headers import SecurityHeadersMiddleware
from tripl.services.settings import app_settings_service


def _app(extra_headers: list[tuple[bytes, bytes]] | None = None) -> SecurityHeadersMiddleware:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json"), *(extra_headers or [])],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    return SecurityHeadersMiddleware(app)


async def _get(app: object, path: str) -> dict[str, str]:
    transport = ASGITransport(app=app)  # type: ignore[arg-type]
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)
    return {k.lower(): v for k, v in response.headers.items()}


@pytest.fixture(autouse=True)
def _headers_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "security_headers_enabled", True)


@pytest.mark.asyncio
async def test_api_response_is_not_cacheable() -> None:
    headers = await _get(_app(), "/api/v1/projects")

    assert headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_api_response_keeps_its_own_cache_control() -> None:
    app = _app([(b"cache-control", b"private, max-age=300")])

    headers = await _get(app, "/api/v1/projects/x/photos/y")

    assert headers["cache-control"] == "private, max-age=300"


@pytest.mark.asyncio
async def test_non_api_response_gets_no_cache_control() -> None:
    headers = await _get(_app(), "/assets/app.js")

    assert "cache-control" not in headers


@pytest.fixture
def metrics_app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(settings, "prometheus_metrics_enabled", True)
    monkeypatch.setattr(app_settings_service, "apply_startup_service_overrides", lambda: [])
    monkeypatch.setattr(settings, "prometheus_metrics_token", "s3cret-token")
    spec = importlib.util.find_spec("tripl.main")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app: FastAPI = module.app
    return app


def test_metrics_without_token_is_rejected(metrics_app: FastAPI) -> None:
    response = TestClient(metrics_app).get("/metrics")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_metrics_with_wrong_token_is_rejected(metrics_app: FastAPI) -> None:
    client = TestClient(metrics_app)

    wrong = client.get("/metrics", headers={"Authorization": "Bearer nope"})
    wrong_scheme = client.get("/metrics", headers={"Authorization": "Basic s3cret-token"})

    assert wrong.status_code == 401
    assert wrong_scheme.status_code == 401


def test_metrics_with_right_token_is_served(metrics_app: FastAPI) -> None:
    response = TestClient(metrics_app).get(
        "/metrics", headers={"Authorization": "Bearer s3cret-token"}
    )

    assert response.status_code == 200
    assert "tripl_scan_runs_total" in response.text


def test_metrics_stays_open_when_no_token_is_set(
    metrics_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "prometheus_metrics_token", "")

    assert TestClient(metrics_app).get("/metrics").status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "expected"),
    [("/api/v1/projects", "no-store"), ("/health", None)],
)
async def test_unhandled_error_response_follows_the_api_cache_rule(
    metrics_app: FastAPI, path: str, expected: str | None
) -> None:
    handler: Any = metrics_app.exception_handlers[Exception]
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "query_string": b"",
            "scheme": "http",
            "server": ("test", 80),
        }
    )

    response = await handler(request, RuntimeError("boom"))

    assert response.status_code == 500
    assert response.headers.get("cache-control") == expected
