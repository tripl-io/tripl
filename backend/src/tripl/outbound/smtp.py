"""The SMTP relay an email goes through, and the one function that sends mail."""

from __future__ import annotations

import smtplib
from dataclasses import dataclass
from email.message import EmailMessage

from tripl.config import SMTP_SECURITY_IMPLICIT_TLS, SMTP_SECURITY_STARTTLS
from tripl.outbound import safe_smtp

# Long enough for a busy relay to answer, short enough that a caller waiting on
# the send does not look hung. A client that speaks the wrong protocol does not
# fail to connect: it stalls until exactly this deadline.
SMTP_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class EmailConfig:
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: str
    # One of config.SMTP_SECURITY_MODES. A string rather than a bool because
    # the three transports are not orderable: implicit TLS is not "more" than
    # STARTTLS, it is a different conversation from the first byte.
    smtp_security: str
    smtp_from_address: str
    #: Whether a per-destination From: override may replace ``smtp_from_address``
    #: (critique #16). True for the operator scope — which, on a self-hosted
    #: instance, includes the default organization — and for an organization
    #: that supplies its OWN relay. False when an organization's mail goes out
    #: through the operator's relay: the operator's server must not send under
    #: a sender the organization picked, so the configured sender is used.
    from_override_allowed: bool = True
    #: Whether ``smtp_host`` is an organization's own host that passed the
    #: private-address guard (``app_settings_service.email_config_for``). Such a relay is connected
    #: to through ``outbound.safe_smtp``: the name is resolved and vetted again
    #: right before the connection, which goes to the vetted address.
    smtp_host_guarded: bool = False


def email_sender_for(override: str | None, email_config: EmailConfig) -> str:
    """The From: address an alert email goes out under (critique #16).

    A destination's ``email_from_address`` is honoured only when the relay
    belongs to the scope that set it (``from_override_allowed``); otherwise the
    relay's configured sender is used and the override is silently ignored.
    """
    if override and email_config.from_override_allowed:
        return override
    return email_config.smtp_from_address


def single_line(value: str) -> str:
    """Fold any line break (and runs of whitespace) into single spaces.

    Rule and project names are validated with ``strip()`` only, so an inner
    newline is legal — and an email ``Subject`` or a Jira summary carrying one is
    refused outright (``EmailMessage`` raises), failing every delivery of that
    rule on every retry.
    """
    return " ".join(value.split())


def parse_email_recipients(value: str | None) -> list[str]:
    if not value:
        return []
    return [r.strip() for r in value.split(",") if r.strip()]


def send(
    *,
    relay: EmailConfig,
    from_address: str,
    recipients: list[str],
    subject: str,
    body: str,
) -> None:
    """Send one plain-text message through ``relay``; raise on any refusal.

    A guarded relay (``smtp_host_guarded``: an organization's own) is connected
    to through :func:`safe_smtp.open_pinned`: the host is resolved and vetted
    once more and the socket opened to that address, with the certificate
    checked against the name.
    """
    msg = EmailMessage()
    msg["From"] = from_address
    msg["To"] = ", ".join(recipients)
    # Backstop for subjects not folded by their builder (digest, sunset,
    # account mail): a header with a line break raises here.
    msg["Subject"] = single_line(subject)
    msg.set_content(body)
    # Implicit TLS needs SMTP_SSL: the server's greeting arrives already
    # encrypted, and the plaintext 220 that smtplib.SMTP blocks waiting for is
    # never spoken. STARTTLS connects in the clear and upgrades after it.
    implicit_tls = relay.smtp_security == SMTP_SECURITY_IMPLICIT_TLS
    connection: smtplib.SMTP
    if relay.smtp_host_guarded:
        connection = safe_smtp.open_pinned(
            relay.smtp_host,
            relay.smtp_port,
            implicit_tls=implicit_tls,
            timeout=SMTP_TIMEOUT_SECONDS,
        )
    else:
        smtp_cls = smtplib.SMTP_SSL if implicit_tls else smtplib.SMTP
        connection = smtp_cls(relay.smtp_host, relay.smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
    with connection as conn:
        if relay.smtp_security == SMTP_SECURITY_STARTTLS:
            conn.starttls()
        if relay.smtp_username:
            conn.login(relay.smtp_username, relay.smtp_password)
        refused = conn.send_message(msg)
    # smtplib raises only when every recipient is refused; a partial refusal is
    # returned as {address: (code, reason)}. The whole message counts as failed:
    # a retry may duplicate the mail for those who got it, but an alert that
    # silently missed someone must not read as sent.
    if refused:
        detail = (
            f"SMTP refused {len(refused)} of {len(recipients)} recipients: "
            f"{', '.join(sorted(refused))}"
        )
        raise ValueError(detail)
