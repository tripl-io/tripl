"""An organization's AI and embedding endpoints are sent to through the pinned transport.

Checking the host and then opening the URL with urllib was check-then-connect:
urllib resolved the name again, so a short-TTL name could pass the check
publicly and be connected to privately. A guarded endpoint (``host_guard`` /
``embedding_host_guard``: the URL came from an organization) now goes through
``safe_http.send_pinned``, which resolves once, vets every address, connects
to the vetted one and follows no redirect; such an endpoint must be https. The
operator's endpoint may be private, so it goes through a no-redirect urllib
opener.
"""

from __future__ import annotations

import json
import socket
import urllib.request
from dataclasses import replace
from typing import Any

import pytest

from tripl.core import safe_http
from tripl.services.ai import llm_service
from tripl.services.orgs import org_settings_service
from tripl.services.search import embedding_service
from tripl.services.settings import settings_probe
from tripl.services.settings.app_settings_ai import AiConfig

ORG_AI_URL = "https://llm.acme.example.com/v1"
ORG_EMBED_URL = "https://embed.acme.example.com/v1"
COMPLETION = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()


def _config(**overrides: Any) -> AiConfig:
    base = AiConfig(
        ai_enabled=True,
        ai_base_url=ORG_AI_URL,
        ai_model="m",
        ai_api_key="sk-org",
        ai_timeout_seconds=7,
        ai_max_output_tokens=100,
        describe_system_prompt="d",
        ask_system_prompt="a",
        alert_explanation_system_prompt="e",
        search_embeddings_enabled=True,
        search_embedding_provider="openai",
        search_embedding_model="embed",
        search_embedding_api_key="sk-embed",
        search_embedding_base_url=ORG_EMBED_URL,
        host_guard=True,
        embedding_host_guard=True,
    )
    return replace(base, **overrides)


class _Pinned:
    """Records each ``send_pinned`` call and answers with a scripted response."""

    def __init__(self, *responses: safe_http.HttpResponse) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, **kwargs: Any
    ) -> safe_http.HttpResponse:
        self.calls.append({"method": method, "url": url, "headers": headers, **kwargs})
        return self._responses.pop(0)


def _refuse(*_args: object, **_kwargs: object) -> Any:
    raise AssertionError("a guarded endpoint went through urllib")


@pytest.fixture
def no_urllib(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", _refuse)


@pytest.fixture
def resolves_privately(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every name resolves to 10.0.0.5; a connection attempt is recorded and refused."""
    connects: list[object] = []

    def connect(*args: object, **_kwargs: object) -> Any:
        connects.append(args)
        raise AssertionError("connected to an address that was not vetted")

    monkeypatch.setattr(
        safe_http,
        "_resolve",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))],
    )
    monkeypatch.setattr(socket, "create_connection", connect)
    return connects


# ── chat completions ────────────────────────────────────────────────────────


def test_a_guarded_completion_is_sent_through_the_pinned_transport(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    pinned = _Pinned(safe_http.HttpResponse(status=200, body=COMPLETION))
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    assert llm_service.complete("s", "u", config=_config()) == "ok"
    assert len(pinned.calls) == 1
    call = pinned.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{ORG_AI_URL}/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-org"
    assert call["field"] == "AI base URL"
    assert call["timeout"] == 7


def test_a_guarded_completion_to_a_private_address_never_connects(
    no_urllib: None, resolves_privately: list[object]
) -> None:
    assert llm_service.complete("s", "u", config=_config()) is None
    assert resolves_privately == []


def test_a_guarded_completion_refuses_a_redirect(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    pinned = _Pinned(safe_http.HttpResponse(status=307, body=b""))
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    assert llm_service.complete("s", "u", config=_config()) is None
    assert len(pinned.calls) == 1


def test_a_guarded_completion_still_retries_a_refused_parameter(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    refusal = json.dumps(
        {"error": {"code": "unsupported_parameter", "param": "max_tokens"}}
    ).encode()
    pinned = _Pinned(
        safe_http.HttpResponse(status=400, body=refusal),
        safe_http.HttpResponse(status=200, body=COMPLETION),
    )
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    assert llm_service.complete("s", "u", config=_config()) == "ok"
    assert len(pinned.calls) == 2


def test_a_guarded_plain_http_endpoint_is_refused(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    pinned = _Pinned()
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    config = _config(ai_base_url="http://llm.acme.example.com/v1")
    assert llm_service.complete("s", "u", config=config) is None
    assert pinned.calls == []


@pytest.mark.parametrize("field", ["ai_base_url", "search_embedding_base_url"])
def test_an_organization_cannot_save_a_plain_http_endpoint(field: str) -> None:
    with pytest.raises(ValueError, match="must be an https URL"):
        org_settings_service._check_public_hosts({field: "http://llm.acme.example.com/v1"})


@pytest.mark.asyncio
async def test_the_ai_probe_names_a_saved_plain_http_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinned = _Pinned()
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    config = _config(ai_base_url="http://llm.acme.example.com/v1")

    result = await settings_probe.probe_ai(config, "ping")

    assert result.ok is False
    assert result.message == "The organization's AI base URL must be an https URL."
    assert pinned.calls == []


def test_the_operators_endpoint_keeps_the_urllib_opener(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    class _Response:
        status = 200

        def __enter__(self) -> _Response:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def read(self, _limit: int = -1) -> bytes:
            return COMPLETION

    def opener(_self: object, request: Any, timeout: float | None = None) -> _Response:
        opened.append(request.full_url)
        return _Response()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", opener)
    monkeypatch.setattr(safe_http, "send_pinned", _refuse)
    config = _config(host_guard=False, ai_base_url="http://localhost:11434/v1")
    assert llm_service.complete("s", "u", config=config) == "ok"
    assert opened == ["http://localhost:11434/v1/chat/completions"]


# ── embeddings ──────────────────────────────────────────────────────────────


def _vectors(width: int) -> bytes:
    return json.dumps({"data": [{"index": 0, "embedding": [0.01] * width}]}).encode()


def test_a_guarded_embedding_is_sent_through_the_pinned_transport(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    pinned = _Pinned(safe_http.HttpResponse(status=200, body=_vectors(4)))
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    assert embedding_service.embed_texts(["hello"], config=_config(), timeout=9) == [[0.01] * 4]
    assert len(pinned.calls) == 1
    call = pinned.calls[0]
    assert call["url"] == f"{ORG_EMBED_URL}/embeddings"
    assert call["headers"]["Authorization"] == "Bearer sk-embed"
    assert call["field"] == "Search embedding base URL"
    assert call["timeout"] == 9


def test_a_guarded_embedding_error_status_gives_no_vectors(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    pinned = _Pinned(safe_http.HttpResponse(status=302, body=b""))
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    assert embedding_service.embed_texts(["hello"], config=_config()) == []


def test_a_guarded_embedding_to_a_private_address_never_connects(
    no_urllib: None, resolves_privately: list[object]
) -> None:
    assert embedding_service.embed_texts(["hello"], config=_config()) == []
    assert resolves_privately == []


def test_a_guarded_plain_http_embedding_endpoint_is_refused(
    monkeypatch: pytest.MonkeyPatch, no_urllib: None
) -> None:
    pinned = _Pinned()
    monkeypatch.setattr(safe_http, "send_pinned", pinned)
    config = _config(search_embedding_base_url="http://embed.acme.example.com/v1")
    assert embedding_service.embed_texts(["hello"], config=config) == []
    assert pinned.calls == []
