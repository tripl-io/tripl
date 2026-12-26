"""The chat and embedding clients apply one redirect and size policy.

Both the operator's and an organization's endpoint are sent to through
``safe_http.send``. Only the choice of a pinned connection differs: the
operator's endpoint may be private, on a hosted instance too.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tripl.config import settings
from tripl.services.ai import llm_service
from tripl.services.search import embedding_service
from tripl.services.settings.app_settings_ai import AiConfig, env_ai_config


@dataclass
class _Endpoint:
    """A local endpoint: ``/redirected/*`` would answer well if it were reached."""

    status: int = 200
    padding: int = 0
    seen: list[str] = field(default_factory=list)
    base_url: str = ""


_GOOD = {
    "choices": [{"message": {"content": "ok"}}],
    "data": [{"index": 0, "embedding": [0.1, 0.2]}],
}


@pytest.fixture
def endpoint() -> Iterator[_Endpoint]:
    state = _Endpoint()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state.seen.append(self.path)
            redirected = self.path.startswith("/redirected")
            body = json.dumps({**_GOOD, "padding": "x" * state.padding}).encode()
            self.send_response(200 if redirected else state.status)
            if 300 <= state.status < 400 and not redirected:
                self.send_header("Location", f"{state.base_url}/redirected")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = _answer
        do_POST = _answer

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    state.base_url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


def _config(base_url: str) -> AiConfig:
    """The operator's config: neither endpoint is guarded."""
    return replace(
        env_ai_config(),
        ai_enabled=True,
        ai_api_key="key",
        ai_base_url=base_url,
        ai_timeout_seconds=5,
        search_embeddings_enabled=True,
        search_embedding_provider="openai",
        search_embedding_api_key="key",
        search_embedding_base_url=base_url,
    )


def _chat(config: AiConfig) -> str | None:
    return llm_service.complete("system", "user", config=config)


def _embed(config: AiConfig) -> list[list[float]]:
    return embedding_service.embed_texts(["hello"], config=config, timeout=5)


_CLIENTS = [
    pytest.param(_chat, "/chat/completions", "ok", None, llm_service, id="chat"),
    pytest.param(_embed, "/embeddings", [[0.1, 0.2]], [], embedding_service, id="embeddings"),
]
_client = pytest.mark.parametrize(("call", "path", "good", "nothing", "module"), _CLIENTS)


@_client
@pytest.mark.parametrize("hosted", [False, True])
def test_the_operators_private_endpoint_is_reached(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: _Endpoint,
    call: Callable[[AiConfig], object],
    path: str,
    good: object,
    nothing: object,
    module: object,
    hosted: bool,
) -> None:
    monkeypatch.setattr(settings, "outbound_public_hosts_only", hosted)
    assert call(_config(endpoint.base_url)) == good
    assert endpoint.seen == [path]


@_client
@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_never_followed(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: _Endpoint,
    call: Callable[[AiConfig], object],
    path: str,
    good: object,
    nothing: object,
    module: object,
    hosted: bool,
    status: int,
) -> None:
    monkeypatch.setattr(settings, "outbound_public_hosts_only", hosted)
    endpoint.status = status
    assert call(_config(endpoint.base_url)) == nothing
    assert endpoint.seen == [path]


@_client
def test_an_answer_over_the_size_cap_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: _Endpoint,
    call: Callable[[AiConfig], object],
    path: str,
    good: object,
    nothing: object,
    module: object,
) -> None:
    monkeypatch.setattr(module, "_MAX_RESPONSE_BYTES", 1000)
    assert call(_config(endpoint.base_url)) == good
    endpoint.padding = 1000
    assert call(_config(endpoint.base_url)) == nothing
    assert endpoint.seen == [path, path]
