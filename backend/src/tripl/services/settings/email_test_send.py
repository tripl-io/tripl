"""Send one probe email using the instance's SMTP settings.

Unlike ``alerting_test_send`` (which tests a saved alert destination), this
verifies the instance relay directly because account mail sends asynchronously
and returns neutral responses on failure. Blocking: call via ``asyncio.to_thread``.
"""

from __future__ import annotations

from tripl.alerting_validation import validate_email_address, validate_sender_address
from tripl.outbound import smtp
from tripl.outbound.smtp import EmailConfig

TEST_SUBJECT = "tripl SMTP test"
TEST_BODY = (
    "This is a test message from tripl.\n\n"
    "If you are reading it, the instance can reach your SMTP relay, and password "
    "reset links and alert email will be delivered.\n"
)


def send_test_email(*, email_config: EmailConfig, recipient: str) -> None:
    """Deliver one probe email, or raise ``ValueError`` / transport error on failure.

    Validates host, sender (required by ``email_can_send`` for account mail),
    and recipient before opening a socket so missing configuration is reported
    explicitly.
    """
    if not email_config.smtp_host:
        raise ValueError("No SMTP host is configured, so nothing can be sent.")
    if not email_config.smtp_from_address:
        raise ValueError(
            "No default From: address is configured. Password reset, verification and "
            "invitation mail is not sent without one, even when the relay itself is "
            "reachable."
        )
    # Shared with ``alerting_test_send`` so both diagnostics agree on valid senders.
    validate_sender_address(email_config.smtp_from_address)
    address = validate_email_address(recipient)

    # The transport account mail uses (``account_mail.send``), but a failure
    # raises here: reporting it is the point of the test.
    smtp.send(
        relay=email_config,
        from_address=email_config.smtp_from_address,
        recipients=[address],
        subject=TEST_SUBJECT,
        body=TEST_BODY,
    )
