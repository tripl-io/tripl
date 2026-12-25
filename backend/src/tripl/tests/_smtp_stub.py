"""A stand-in transport for the channel senders."""

from __future__ import annotations

import io
import urllib.request
from http.client import HTTPMessage

import pytest

from tripl.worker.tasks import alerts_channels


class _StubResponse(io.BytesIO):
    def __init__(self, url: str, code: int, headers: HTTPMessage, body: bytes) -> None:
        super().__init__(body)
        self.url = url
        self.code = code
        self.status = code
        self.msg = "stub"
        self.reason = "stub"
        self.headers = headers

    def info(self) -> HTTPMessage:
        return self.headers

    def geturl(self) -> str:
        return self.url


class _StubTransport(urllib.request.HTTPSHandler, urllib.request.HTTPHandler):
    """Answers each hop from a scripted map and records what was requested.

    Subclassing *both* handlers matters: ``build_opener`` only drops a default
    handler when a supplied one is an instance of it, so an https-only stub
    would leave the real ``HTTPHandler`` registered ahead of ours and an http
    hop would leave the machine.
    """

    def __init__(self, responses: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        super().__init__()
        self.responses = responses
        self.requested: list[str] = []
        self.sent_headers: list[dict[str, str]] = []

    def https_open(self, req: urllib.request.Request) -> _StubResponse:
        self.requested.append(req.full_url)
        # header_items() is what urllib would put on the wire: the request's own
        # headers merged over the unredirected ones.
        self.sent_headers.append({name.lower(): value for name, value in req.header_items()})
        code, headers, body = self.responses[req.full_url]
        message = HTTPMessage()
        for name, value in headers.items():
            message[name] = value
        return _StubResponse(req.full_url, code, message, body)

    # Registered for http:// too, so a hop to http would be recorded, not sent.
    def http_open(self, req: urllib.request.Request) -> _StubResponse:
        return self.https_open(req)


def _install_stub_transport(
    monkeypatch: pytest.MonkeyPatch,
    responses: dict[str, tuple[int, dict[str, str], bytes]],
) -> _StubTransport:
    handler = _StubTransport(responses)
    opener = urllib.request.build_opener(
        # An empty proxy map keeps a proxied CI environment from rewriting the hop.
        urllib.request.ProxyHandler({}),
        alerts_channels._ValidatingRedirectHandler,
        handler,
    )
    monkeypatch.setattr(alerts_channels, "_REDIRECT_SAFE_OPENER", opener)
    return handler
