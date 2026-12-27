"""Email section of the runtime settings: the SMTP relay config and its guards.

Sibling of :mod:`tripl.services.settings.app_settings_service`; callers import these
names directly from here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from tripl.alerting_validation import reject_private_host
from tripl.config import settings
from tripl.outbound.smtp import EmailConfig
from tripl.services.settings.app_settings_core import build_service_values
from tripl.services.settings.app_settings_fields import EMAIL_FIELDS

if TYPE_CHECKING:
    from tripl.services.settings.app_settings_sources import ResolvedSettings

# Records keep the facade's logger name, so log filters and captures that
# match ``tripl.services.settings.app_settings_service`` still see them.
logger = logging.getLogger("tripl.services.settings.app_settings_service")


def env_email_config() -> EmailConfig:
    return build_email_config({})


def build_email_config(overrides: dict[str, Any]) -> EmailConfig:
    return _email_config_from(build_service_values(overrides))


def _email_config_from(
    values: Mapping[str, Any], *, from_override_allowed: bool = True
) -> EmailConfig:
    return EmailConfig(
        **{field: values[field] for field in EMAIL_FIELDS},
        from_override_allowed=from_override_allowed,
    )


def disabled_email_config() -> EmailConfig:
    """What an organization gets when its settings cannot be read: no relay."""
    return EmailConfig(
        smtp_host="",
        smtp_port=int(settings.smtp_port),
        smtp_username="",
        smtp_password="",
        smtp_security=settings.resolved_smtp_security(),
        smtp_from_address="",
        from_override_allowed=False,
    )


def email_can_send(email_config: EmailConfig) -> bool:
    """Whether ``email_config`` has both a relay host and a sender address.

    Account mail goes out under the relay's own From: address. Password-reset and
    verification callers check this before they issue a token, so none is minted for
    mail that cannot leave. Invitations are created without mail too: there the check
    only decides whether the link is also emailed.
    """
    return bool(email_config.smtp_host and email_config.smtp_from_address)


def _guard_smtp_host(resolved: ResolvedSettings, config: EmailConfig) -> EmailConfig:
    """Apply the private-host guard to an organization-supplied SMTP host.

    Blocking (DNS): call via ``asyncio.to_thread`` from async code. Refused
    hosts clear ``smtp_host`` and ``smtp_password`` (mail off); allowed hosts
    set ``smtp_host_guarded=True`` so SMTP connects to the vetted IP.
    """
    if "smtp_host" not in resolved.guarded_hosts or not config.smtp_host:
        return config
    try:
        reject_private_host(config.smtp_host, field="SMTP host")
    except ValueError:
        logger.warning(
            "Organization %s SMTP host refused by the private-address guard",
            resolved.org_scope,
        )
        return replace(config, smtp_host="", smtp_password="")
    return replace(config, smtp_host_guarded=True)


def _normalized_host(host: str) -> str:
    return host.strip().rstrip(".").lower()


def relay_is_scope_owned(resolved: ResolvedSettings) -> bool:
    """Return whether the resolved SMTP relay belongs to the resolved scope.

    Operator scope always owns its relay. An organization owns it only when it
    supplies its own ``smtp_host`` and that host is not the operator's (case and a
    trailing dot are ignored). The operator's relay may trust the app server by
    source IP, so an organization that types that host must not choose the From:.
    """
    if resolved.org_scope is None:
        return True
    if "smtp_host" not in resolved.guarded_hosts:
        return False
    org_host = _normalized_host(str(resolved.values.get("smtp_host") or ""))
    if not org_host:
        return False
    return org_host != _normalized_host(resolved.operator_smtp_host)


def _email_config_of(resolved: ResolvedSettings) -> EmailConfig:
    return _email_config_from(resolved.values, from_override_allowed=relay_is_scope_owned(resolved))


def email_config_for(resolved: ResolvedSettings) -> EmailConfig:
    """The email config of a resolution, with an organization's own SMTP host guarded.

    The private-host guard applies in every deployment mode, self-hosted included.
    """
    return _guard_smtp_host(resolved, _email_config_of(resolved))
