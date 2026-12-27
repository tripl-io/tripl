"""DNS-pinned SMTP connections for organization-configured relays.

Resolves the host once, vets every returned IP via
:func:`tripl.core.safe_http.public_address` to prevent DNS rebinding, and dials
the vetted IP directly. Keeps SNI and TLS certificate verification against the
configured hostname for both STARTTLS and implicit TLS (``smtplib``'s default
context does not verify certificates).

Operator relays bypass this module so self-hosted private relays work.
Blocking (DNS, socket): call via ``asyncio.to_thread`` from async code.
"""

from __future__ import annotations

import smtplib
import socket
import ssl

from tripl.core.safe_http import Deadline, public_address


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
    """Open an SMTP connection to the vetted public IP of ``host``.

    Raises ``safe_http.PrivateHostError`` for private addresses, ``OSError`` on
    resolution or connect failure, and ``TimeoutError`` on lookup timeout.
    """
    address = public_address(host, port, field="SMTP host", deadline=Deadline(timeout))
    context = ssl.create_default_context()
    if implicit_tls:
        return PinnedSMTPSSL(host, port, pinned_ip=address, timeout=timeout, context=context)
    return PinnedSMTP(host, port, pinned_ip=address, timeout=timeout, context=context)


__all__ = ["PinnedSMTP", "PinnedSMTPSSL", "open_pinned"]
