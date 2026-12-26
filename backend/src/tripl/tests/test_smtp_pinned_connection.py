"""An organization's own SMTP relay is reached at the address that was vetted.

Checking the host and then handing the NAME to smtplib let smtplib resolve it
again, so a short-TTL name could pass the check publicly and then connect to an
internal address. A guarded relay (``EmailConfig.smtp_host_guarded``) now goes
through ``safe_smtp``: resolved once, every address vetted, the socket opened
to the vetted one, and TLS (implicit or STARTTLS) verified against the
configured name. The org's "Send test email" no longer echoes what the far end
said for such a relay. The socket layer is faked here; nothing leaves the
process.
"""

from __future__ import annotations

import io
import smtplib
import socket
import ssl
import uuid
from typing import Any

import pytest

from tripl.config import SMTP_SECURITY_IMPLICIT_TLS, SMTP_SECURITY_STARTTLS
from tripl.core import safe_http
from tripl.outbound import safe_smtp, smtp
from tripl.outbound.smtp import SMTP_TIMEOUT_SECONDS, EmailConfig
from tripl.services.settings import email_test_send, settings_probe
from tripl.services.settings.app_settings_email import email_config_for
from tripl.services.settings.app_settings_sources import resolve_settings
from tripl.tests._tenancy import use_multi_tenant

VETTED = "93.184.216.34"
RELAY = "relay.example.com"
ORG_ID = uuid.UUID("00000000-0000-0000-0000-00000000e5a1")


class _FakeSocket:
    """A connected socket replaying a scripted SMTP server, recording what is sent."""

    def __init__(self, replies: list[bytes]) -> None:
        self._replies = io.BytesIO(b"".join(replies))
        self.sent: list[bytes] = []
        self.closed = False

    def makefile(self, *_args: object, **_kwargs: object) -> io.BytesIO:
        return self._replies

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    """Stands in for the verifying TLS context; records the server name asked for."""

    def __init__(self) -> None:
        self.wrapped: list[tuple[object, str | None]] = []

    def wrap_socket(self, sock: object, server_hostname: str | None = None) -> object:
        self.wrapped.append((sock, server_hostname))
        return sock


class _Wire:
    def __init__(self) -> None:
        self.socket: _FakeSocket | None = None
        self.connects: list[tuple[tuple[str, int], object]] = []
        self.context = _FakeContext()
        self.contexts_made = 0


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> _Wire:
    """The relay name resolves to one public address; connections are scripted."""
    state = _Wire()

    def resolve(*_args: object, **_kwargs: object) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (VETTED, 0))]

    def connect(address: tuple[str, int], timeout: object = None, *_rest: object) -> _FakeSocket:
        state.connects.append((address, timeout))
        assert state.socket is not None, "the test did not script a server"
        return state.socket

    def default_context(*_args: object, **_kwargs: object) -> _FakeContext:
        state.contexts_made += 1
        return state.context

    monkeypatch.setattr(safe_http, "_resolve", resolve)
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(socket, "getfqdn", lambda *_a: "tripl.test")
    monkeypatch.setattr(safe_smtp.ssl, "create_default_context", default_context)
    return state


class _RefusingSmtplib:
    """The module the unguarded path would use; a guarded send must not touch it."""

    @property
    def SMTP(self) -> type:  # mirrors smtplib's own name
        raise AssertionError("a guarded relay was sent through smtplib")

    @property
    def SMTP_SSL(self) -> type:  # mirrors smtplib's own name
        raise AssertionError("a guarded relay was sent through smtplib")


def test_a_guarded_starttls_send_goes_to_the_vetted_address_and_verifies_the_name(
    wire: _Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire.socket = _FakeSocket(
        [
            b"220 relay.example.com ESMTP\r\n",
            b"250-relay.example.com\r\n250 STARTTLS\r\n",  # EHLO
            b"220 go ahead\r\n",  # STARTTLS
            b"250 relay.example.com\r\n",  # EHLO again, inside TLS
            b"250 sender ok\r\n",  # MAIL FROM
            b"250 recipient ok\r\n",  # RCPT TO
            b"354 send it\r\n",  # DATA
            b"250 queued\r\n",
            b"221 bye\r\n",  # QUIT
        ]
    )
    monkeypatch.setattr(smtp, "smtplib", _RefusingSmtplib())
    smtp.send(
        relay=EmailConfig(
            smtp_host=RELAY,
            smtp_port=587,
            smtp_username="",
            smtp_password="",
            smtp_security=SMTP_SECURITY_STARTTLS,
            smtp_from_address="",
            smtp_host_guarded=True,
        ),
        from_address="alerts@example.com",
        recipients=["oncall@example.com"],
        subject="Subject",
        body="Body",
    )
    assert wire.connects == [((VETTED, 587), SMTP_TIMEOUT_SECONDS)]
    assert wire.contexts_made == 1
    assert wire.context.wrapped == [(wire.socket, RELAY)]
    sent = b"".join(wire.socket.sent)
    assert sent.startswith(b"ehlo tripl.test\r\nSTARTTLS\r\n")
    assert b"rcpt to:<oncall@example.com>" in sent
    assert wire.socket.closed is True


def test_implicit_tls_wraps_the_pinned_socket_for_the_configured_name(wire: _Wire) -> None:
    wire.socket = _FakeSocket([b"220 relay.example.com ESMTP\r\n"])
    conn = safe_smtp.open_pinned(RELAY, 465, implicit_tls=True, timeout=5)
    try:
        assert isinstance(conn, safe_smtp.PinnedSMTPSSL)
        assert wire.connects == [((VETTED, 465), 5)]
        assert wire.context.wrapped == [(wire.socket, RELAY)]
    finally:
        conn.close()


def test_a_starttls_connection_is_not_wrapped_before_the_upgrade(wire: _Wire) -> None:
    wire.socket = _FakeSocket([b"220 relay.example.com ESMTP\r\n"])
    conn = safe_smtp.open_pinned(RELAY, 587, implicit_tls=False, timeout=5)
    try:
        assert isinstance(conn, safe_smtp.PinnedSMTP)
        assert wire.connects == [((VETTED, 587), 5)]
        assert wire.context.wrapped == []
    finally:
        conn.close()


def test_a_relay_that_now_resolves_privately_is_never_connected_to(
    wire: _Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        safe_http,
        "_resolve",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 0))],
    )
    with pytest.raises(safe_http.PrivateHostError):
        safe_smtp.open_pinned(RELAY, 587, implicit_tls=False, timeout=5)
    assert wire.connects == []


def test_a_guarded_implicit_tls_send_also_takes_the_pinned_path(
    wire: _Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire.socket = _FakeSocket(
        [
            b"220 relay.example.com ESMTP\r\n",
            b"250 relay.example.com\r\n",  # EHLO
            b"250 sender ok\r\n",
            b"250 recipient ok\r\n",
            b"354 send it\r\n",
            b"250 queued\r\n",
            b"221 bye\r\n",
        ]
    )
    monkeypatch.setattr(smtp, "smtplib", _RefusingSmtplib())
    smtp.send(
        relay=EmailConfig(
            smtp_host=RELAY,
            smtp_port=465,
            smtp_username="",
            smtp_password="",
            smtp_security=SMTP_SECURITY_IMPLICIT_TLS,
            smtp_from_address="",
            smtp_host_guarded=True,
        ),
        from_address="alerts@example.com",
        recipients=["oncall@example.com"],
        subject="Subject",
        body="Body",
    )
    assert wire.connects == [((VETTED, 465), SMTP_TIMEOUT_SECONDS)]
    assert wire.context.wrapped == [(wire.socket, RELAY)]


# ── which configs are guarded ───────────────────────────────────────────────


def _operator() -> dict[str, Any]:
    return {"smtp_host": "operator-relay.example.com", "smtp_from_address": "ops@example.com"}


def test_an_organizations_own_public_relay_is_marked_guarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_multi_tenant(monkeypatch)
    resolved = resolve_settings(
        _operator(),
        {"smtp_host": "acme-relay.example.com", "smtp_from_address": "a@example.com"},
        org_scope=ORG_ID,
    )
    config = email_config_for(resolved)
    assert config.smtp_host == "acme-relay.example.com"
    assert config.smtp_host_guarded is True


def test_the_operators_relay_is_not_guarded() -> None:
    config = email_config_for(resolve_settings(_operator(), None))
    assert config.smtp_host == "operator-relay.example.com"
    assert config.smtp_host_guarded is False


# ── the "Send test email" probe ─────────────────────────────────────────────


def _config(*, guarded: bool) -> EmailConfig:
    return EmailConfig(
        smtp_host=RELAY,
        smtp_port=25,
        smtp_username="",
        smtp_password="",
        smtp_security="none",
        smtp_from_address="ops@example.com",
        smtp_host_guarded=guarded,
    )


def _failing_send(exc: Exception) -> Any:
    def send(**_kwargs: object) -> None:
        raise exc

    return send


BANNER = b"internal-broker.local ESMTP Postfix (Debian)"


@pytest.mark.asyncio
async def test_the_probe_of_a_guarded_relay_hides_what_the_far_end_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        email_test_send, "send_test_email", _failing_send(smtplib.SMTPConnectError(554, BANNER))
    )
    response = await settings_probe.probe_email(_config(guarded=True), "a@example.com")
    assert response.ok is False
    assert response.message == settings_probe.GUARDED_SMTP_FAILURE
    assert "Postfix" not in response.message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        ConnectionRefusedError(111, "Connection refused"),
        TimeoutError("timed out"),
        # Also a ValueError: its text would reveal that a TLS service answered.
        ssl.SSLCertVerificationError(
            1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed"
        ),
    ],
)
async def test_the_probe_of_a_guarded_relay_does_not_tell_refused_from_timed_out(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    monkeypatch.setattr(email_test_send, "send_test_email", _failing_send(exc))
    response = await settings_probe.probe_email(_config(guarded=True), "a@example.com")
    assert response.message == settings_probe.GUARDED_SMTP_FAILURE


@pytest.mark.asyncio
async def test_the_probe_of_a_guarded_relay_still_names_our_own_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        email_test_send,
        "send_test_email",
        _failing_send(ValueError("No SMTP host is configured, so nothing can be sent.")),
    )
    response = await settings_probe.probe_email(_config(guarded=True), "a@example.com")
    assert response.message == "No SMTP host is configured, so nothing can be sent."


@pytest.mark.asyncio
async def test_the_probe_of_the_operators_relay_keeps_the_servers_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        email_test_send, "send_test_email", _failing_send(smtplib.SMTPConnectError(554, BANNER))
    )
    response = await settings_probe.probe_email(_config(guarded=False), "a@example.com")
    assert response.ok is False
    assert "Postfix" in response.message
