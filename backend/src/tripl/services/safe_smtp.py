"""SMTP to a relay an organization typed, connected to the address that was vetted.

An organization's own SMTP host (a guarded host, see
``ResolvedSettings.guarded_hosts``) must be public. Checking the name and then
handing it to ``smtplib`` is check-then-connect: smtplib resolves the name
again, so a short-TTL name can answer publicly for the check and with an
internal address for the connection. Here the name is resolved once, every
address it gives is vetted (:func:`tripl.services.safe_http.public_address`),
and the socket is opened to the vetted address. The SMTP conversation, the TLS
server name (SNI) and the certificate check stay on the configured name, and
the certificate IS checked, for implicit TLS and STARTTLS alike: smtplib's own
default context does not verify it.

The operator's relay never comes here: on a self-hosted instance it may be a
private relay on purpose.

Blocking (DNS, socket): call through ``asyncio.to_thread`` from async code.
"""

from __future__ import annotations

import smtplib
import socket
import ssl

from tripl.services.safe_http import Deadline, public_address


class PinnedSMTP(smtplib.SMTP):
    """``smtplib.SMTP`` that dials ``pinned_ip``; STARTTLS verifies the configured name."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        pinned_ip: str,
        timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        # Set before ``super().__init__``, which connects.
        self._pinned_ip = pinned_ip
        self._tls_context = context
        super().__init__(host, port, timeout=timeout)

    def _get_socket(self, host: str, port: int, timeout: float | None) -> socket.socket:
        return socket.create_connection((self._pinned_ip, port), timeout)

    def starttls(self, *, context: ssl.SSLContext | None = None) -> tuple[int, bytes]:
        # smtplib wraps with ``server_hostname`` set to the name it was given,
        # so the certificate is checked against the configured host.
        return super().starttls(context=context or self._tls_context)


class PinnedSMTPSSL(smtplib.SMTP_SSL):
    """``smtplib.SMTP_SSL`` that dials ``pinned_ip`` and verifies the configured name."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        pinned_ip: str,
        timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        self._pinned_ip = pinned_ip
        super().__init__(host, port, timeout=timeout, context=context)

    def _get_socket(self, host: str, port: int, timeout: float | None) -> socket.socket:
        sock = socket.create_connection((self._pinned_ip, port), timeout)
        try:
            return self.context.wrap_socket(sock, server_hostname=host)
        except BaseException:
            sock.close()
            raise


def open_pinned(host: str, port: int, *, implicit_tls: bool, timeout: float) -> smtplib.SMTP:
    """An SMTP connection to the vetted address of ``host``.

    Raises ``safe_http.PrivateHostError`` (a ``ValueError``) when ``host`` is or
    resolves to a private address, ``OSError`` when it does not resolve or the
    connection fails, and ``TimeoutError`` when the name lookup outlives
    ``timeout``.
    """
    address = public_address(host, port, field="SMTP host", deadline=Deadline(timeout))
    context = ssl.create_default_context()
    if implicit_tls:
        return PinnedSMTPSSL(host, port, pinned_ip=address, timeout=timeout, context=context)
    return PinnedSMTP(host, port, pinned_ip=address, timeout=timeout, context=context)


__all__ = ["PinnedSMTP", "PinnedSMTPSSL", "open_pinned"]
