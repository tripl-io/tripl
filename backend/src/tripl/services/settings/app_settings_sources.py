"""Resolution of the runtime settings: effective values and where each came from.

Sibling of :mod:`tripl.services.settings.app_settings_service`; callers import these
names directly from here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from tripl.config import SMTP_SECURITY_NONE, SMTP_SECURITY_STARTTLS, Settings, settings
from tripl.services.orgs.org_settings_merge import merge_org_values
from tripl.services.settings.app_settings_core import _org_values, build_service_values
from tripl.services.settings.app_settings_fields import (
    EDITABLE_FIELDS,
    ORG_FIELDS,
    PROMPT_DEFAULTS,
    REPORTED_FIELDS,
    SECRET_FIELDS,
    SettingSource,
)


@dataclass(frozen=True)
class ResolvedSettings:
    """Every editable field's effective value, and where each one came from."""

    values: dict[str, Any]
    sources: dict[str, SettingSource]
    #: ``None`` for the operator view; else the scope that was resolved.
    org_scope: uuid.UUID | None
    #: The raw overrides of the scope being viewed (operator or organization).
    overridden_fields: tuple[str, ...]
    #: Guarded host fields whose value an ORGANIZATION supplied (every organization
    #: scope, any deployment mode); checked against private addresses at use time.
    guarded_hosts: frozenset[str]
    #: Operator effective SMTP host (override over env), retained on org views
    #: so an org typing the operator host is not treated as owning that relay.
    operator_smtp_host: str = ""


def resolve_settings(
    operator_overrides: dict[str, Any],
    org_overrides: dict[str, Any] | None,
    *,
    org_scope: uuid.UUID | None = None,
) -> ResolvedSettings:
    """Resolve effective settings for operator scope (``org_overrides=None``) or an org.

    Org views merge org overrides, operator overrides, and env via
    :mod:`tripl.services.orgs.org_settings_merge`.
    """
    base = build_service_values(operator_overrides)
    base_sources: dict[str, SettingSource] = {
        field: _setting_source(field, base[field], operator_overrides) for field in REPORTED_FIELDS
    }
    if org_overrides is None:
        return ResolvedSettings(
            values=base,
            sources=base_sources,
            org_scope=None,
            overridden_fields=tuple(sorted(k for k in operator_overrides if k in EDITABLE_FIELDS)),
            guarded_hosts=frozenset(),
        )
    merged = merge_org_values(
        base,
        _org_values(org_overrides),
        org_fields=ORG_FIELDS,
        secret_fields=SECRET_FIELDS,
        inherit_groups=settings.org_settings_operator_fallback == "all",
        code_default=_group_default,
    )
    sources = dict(base_sources)
    for field, provenance in merged.provenance.items():
        if provenance == "org":
            sources[field] = "org"
        elif provenance == "group_default":
            sources[field] = "default"
        elif provenance == "disabled":
            sources[field] = "disabled"
    return ResolvedSettings(
        values=merged.values,
        sources=sources,
        org_scope=org_scope,
        overridden_fields=tuple(sorted(k for k in org_overrides if k in ORG_FIELDS)),
        # Every non-operator org scope is guarded; self-hosted default org uses
        # the operator branch above and is never guarded.
        guarded_hosts=merged.org_hosts,
        operator_smtp_host=str(base.get("smtp_host") or ""),
    )


def _group_default(field: str) -> Any:
    default = _code_default(field)
    return "" if default is _NO_DEFAULT else default


_NO_DEFAULT = object()


# Fields whose reported default is derived rather than a direct class default.
# ``smtp_security`` defaults to "" and falls back to ``smtp_use_tls``; derive
# from ``smtp_use_tls``'s class default so fresh instances report "default".
_DERIVED_DEFAULTS: dict[str, Any] = {
    "smtp_security": (
        SMTP_SECURITY_STARTTLS
        if Settings.model_fields["smtp_use_tls"].get_default()
        else SMTP_SECURITY_NONE
    ),
    # Not a ``Settings`` field at all: nothing but an organization delivers it.
    "gcs_photo_credentials_json": "",
}


def _code_default(field: str) -> Any:
    """What this field holds when nothing — no env var, no .env line — delivered it."""
    if field in _DERIVED_DEFAULTS:
        return _DERIVED_DEFAULTS[field]
    # ``model_fields`` is read off the CLASS: instance access is deprecated in
    # pydantic 2.11+ and this project pins 2.13.
    info = Settings.model_fields.get(field)
    if info is not None and not info.is_required():
        return info.get_default(call_default_factory=True)
    return PROMPT_DEFAULTS.get(field, _NO_DEFAULT)


def _setting_source(field: str, value: Any, overrides: dict[str, Any]) -> SettingSource:
    """Return whether ``value`` came from ``override``, ``default``, or ``env``.

    Checks ``overrides`` first so an override equal to the default still reports
    ``override``. An env var set to (or normalized to) the built-in default
    reports ``default`` because it is indistinguishable from unset.
    """
    if field in overrides:
        return "override"
    default = _code_default(field)
    # ``type(value) is type(default)`` keeps Python's ``False == 0`` from matching
    # a bool field against an int default.
    if default is not _NO_DEFAULT and type(value) is type(default) and value == default:
        return "default"
    return "env"
