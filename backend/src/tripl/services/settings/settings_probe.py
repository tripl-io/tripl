"""The "Test connection" / "Send test email" probes, for any settings scope.

Shared by the ``/orgs/{org}/settings`` and
``/platform/settings`` routes, which differ only in WHICH resolved config they
hand in. Both always answer (ok, message) rather than raising: a provider or a
relay refusing us is the answer the caller asked for, not a server fault.
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlparse

from tripl.outbound.smtp import EmailConfig
from tripl.schemas.app_settings import SettingsTestResponse
from tripl.services.ai import llm_service
from tripl.services.settings import email_test_send
from tripl.services.settings.app_settings_ai import AiConfig

logger = logging.getLogger(__name__)


async def probe_ai(config: AiConfig, prompt: str) -> SettingsTestResponse:
    if not llm_service.is_enabled(config):
        return SettingsTestResponse(
            ok=False,
            message="AI is disabled or no API key is configured.",
        )
    if config.host_guard and urlparse(config.ai_base_url).scheme.lower() != "https":
        # llm_service refuses it with only a log line; one saved before https
        # was required on save would otherwise read "No response from provider."
        return SettingsTestResponse(
            ok=False, message="The organization's AI base URL must be an https URL."
        )
    try:
        raw = await asyncio.to_thread(
            llm_service.complete,
            "You are a connection test endpoint. Keep the response short.",
            prompt,
            max_tokens=20,
            temperature=0,
            config=config,
        )
    except Exception as exc:
        logger.warning("AI settings test failed", exc_info=True)
        return SettingsTestResponse(ok=False, message=str(exc))
    message = (raw or "").strip()
    return SettingsTestResponse(ok=bool(message), message=message or "No response from provider.")


#: What an organization's own relay (``EmailConfig.smtp_host_guarded``) gets
#: back instead of the exception text when the probe fails on the wire.
GUARDED_SMTP_FAILURE = (
    "The test message could not be sent through this SMTP relay. Check the host, "
    "port, security mode and credentials, and that the relay's TLS certificate is "
    "valid for this host name."
)


async def probe_email(config: EmailConfig, recipient: str) -> SettingsTestResponse:
    """Send one probe message with ``config`` and report what happened.

    For the operator's relay the error text is passed through verbatim because
    a useful SMTP diagnostic is the server's own words ("535 authentication
    failed", a connection timeout); smtplib carries the relay's response in
    there, never the credential we sent.

    An organization's own relay gets :data:`GUARDED_SMTP_FAILURE` for anything
    that happened on the wire: the exception text carries whatever the far end
    said (its greeting banner included) and tells a refused connection from a
    timeout, which would make this button a port scanner and banner reader for
    any host an organization admin can type. Our own validation messages
    (``ValueError``: a missing setting, a refused From: address, a private
    host) are still shown, since they carry nothing from the far end.
    """
    try:
        await asyncio.to_thread(
            email_test_send.send_test_email,
            email_config=config,
            recipient=recipient,
        )
    except Exception as exc:
        logger.warning("SMTP settings test failed", exc_info=True)
        if config.smtp_host_guarded and not _is_own_validation_error(exc):
            return SettingsTestResponse(ok=False, message=GUARDED_SMTP_FAILURE)
        return SettingsTestResponse(ok=False, message=str(exc))
    return SettingsTestResponse(ok=True, message=f"Test message sent to {recipient}.")


def _is_own_validation_error(exc: Exception) -> bool:
    # smtplib's and the socket layer's errors are all ``OSError``, and some of
    # them are ``ValueError`` too: a failed certificate check
    # (``ssl.SSLCertVerificationError``) would otherwise reveal that a TLS
    # service answered. A ``UnicodeError`` is a ``ValueError`` that can quote a
    # server's bytes.
    return isinstance(exc, ValueError) and not isinstance(exc, (OSError, UnicodeError))
