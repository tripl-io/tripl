"""Field catalogue of the runtime settings (see ``services.settings.app_settings_service``).

Which fields exist, how they are grouped into sections, which are secret, which
an organization may set for itself and which are applied onto ``settings`` at
startup. Pure constants: no database, no ``settings`` singleton.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from tripl.services.ai.ai_defaults import (
    DEFAULT_ALERT_EXPLANATION_SYSTEM_PROMPT,
    DEFAULT_ASK_SYSTEM_PROMPT,
    DEFAULT_DESCRIBE_SYSTEM_PROMPT,
)

# Provenance of a resolved setting value: ``override`` is the operator override,
# ``org`` is an organization override, ``disabled`` is a group withheld by
# ``ORG_SETTINGS_OPERATOR_FALLBACK=none``, ``env`` is an environment value, and
# ``default`` matches the built-in default (see ``_setting_source``).
SettingSource = Literal["env", "override", "default", "org", "disabled"]


RUNTIME_FIELDS = (
    "app_base_url",
    "scan_row_limit_default",
    "metrics_row_limit_default",
)


SECURITY_FIELDS = (
    "cors_allow_origins",
    "session_cookie_name",
    "session_ttl_hours",
    "session_cookie_secure",
    "security_headers_enabled",
    "hsts_enabled",
    "hsts_max_age_seconds",
    "content_security_policy",
    "rate_limit_enabled",
    "rate_limit_login_per_minute",
    "rate_limit_register_per_hour",
    "rate_limit_trust_forwarded_for",
    "registration_mode",
)


STORAGE_FIELDS = (
    "photo_storage_backend",
    "photo_local_dir",
    "photo_max_size_mb",
    "photo_allowed_mime",
    "gcs_photo_bucket",
    "gcs_photo_credentials_path",
    "gcs_photo_public",
    "gcs_photo_signed_url_ttl_seconds",
)


OBSERVABILITY_FIELDS = (
    "request_id_header",
    "log_level",
    "log_json",
    "prometheus_metrics_enabled",
    "otel_exporter_otlp_endpoint",
    "otel_service_name",
)


EMAIL_FIELDS = (
    "smtp_host",
    "smtp_port",
    "smtp_username",
    "smtp_password",
    # Sole transport-security setting; ``smtp_use_tls`` is a deprecated env
    # fallback only and is intentionally omitted here.
    "smtp_security",
    "smtp_from_address",
)


AI_FIELDS = (
    "ai_enabled",
    "ai_base_url",
    "ai_model",
    "ai_api_key",
    "ai_timeout_seconds",
    "ai_max_output_tokens",
    "describe_system_prompt",
    "ask_system_prompt",
    "alert_explanation_system_prompt",
    "search_embeddings_enabled",
    "search_embedding_provider",
    "search_embedding_model",
    "search_embedding_api_key",
)


#: The built-in system prompts. Not ``Settings`` fields: no environment variable
#: delivers them, so these are both their env value and their default.
PROMPT_DEFAULTS: dict[str, str] = {
    "describe_system_prompt": DEFAULT_DESCRIBE_SYSTEM_PROMPT,
    "ask_system_prompt": DEFAULT_ASK_SYSTEM_PROMPT,
    "alert_explanation_system_prompt": DEFAULT_ALERT_EXPLANATION_SYSTEM_PROMPT,
}


FIELD_SECTIONS: dict[str, tuple[str, ...]] = {
    "runtime": RUNTIME_FIELDS,
    "security": SECURITY_FIELDS,
    "storage": STORAGE_FIELDS,
    "observability": OBSERVABILITY_FIELDS,
    "email": EMAIL_FIELDS,
    "ai": AI_FIELDS,
}


# Operator-read-only AI fields kept outside ``FIELD_SECTIONS`` so
# ``EDITABLE_FIELDS`` excludes them: changing the operator endpoint or vector
# width invalidates existing pgvector embeddings silently. Still reported with
# ``sources``; organizations may set ``search_embedding_base_url`` in ``ORG_FIELDS``.
READ_ONLY_ENV_FIELDS: tuple[str, ...] = (
    "search_embedding_base_url",
    "search_embedding_dimensions",
)


EDITABLE_FIELDS = frozenset(
    field for section_fields in FIELD_SECTIONS.values() for field in section_fields
)


#: All fields with resolved values and sources (editable plus org-settable
#: fields that are read-only or absent in operator scope).
REPORTED_FIELDS = EDITABLE_FIELDS | {"search_embedding_base_url", "gcs_photo_credentials_json"}


SECRET_FIELDS = frozenset(
    {"ai_api_key", "search_embedding_api_key", "smtp_password", "gcs_photo_credentials_json"}
)


def section_payload(fields: tuple[str, ...], values: Mapping[str, Any]) -> dict[str, Any]:
    """``fields`` as a settings response shows them: a secret only as ``*_configured``."""
    return {
        **{field: values[field] for field in fields if field not in SECRET_FIELDS},
        **{
            f"{field.removesuffix('_json')}_configured": bool(values[field])
            for field in fields
            if field in SECRET_FIELDS
        },
    }


# The chat half of the AI section.
AI_CHAT_FIELDS: tuple[str, ...] = (
    "ai_enabled",
    "ai_base_url",
    "ai_model",
    "ai_api_key",
    "ai_timeout_seconds",
    "ai_max_output_tokens",
    "describe_system_prompt",
    "ask_system_prompt",
    "alert_explanation_system_prompt",
)


# Org-settable search-embedding fields (each org owns its vector provenance and
# re-embeds only its own docs). ``search_embedding_dimensions`` stays global
# because the pgvector column width is fixed instance-wide.
EMBEDDING_FIELDS: tuple[str, ...] = (
    "search_embeddings_enabled",
    "search_embedding_provider",
    "search_embedding_model",
    "search_embedding_base_url",
    "search_embedding_api_key",
)


# Org-settable photo storage fields. Excludes server paths (``photo_local_dir``,
# ``gcs_photo_credentials_path``) so orgs cannot read or write host files, and
# adds encrypted ``gcs_photo_credentials_json``. Size and MIME lists are capped
# and narrowed against operator limits.
STORAGE_ORG_FIELDS: tuple[str, ...] = (
    "photo_storage_backend",
    "photo_max_size_mb",
    "photo_allowed_mime",
    "gcs_photo_bucket",
    "gcs_photo_credentials_json",
    "gcs_photo_public",
    "gcs_photo_signed_url_ttl_seconds",
)


# Fields an organization may override (mail, AI chat, embeddings, photo storage
# and row limits). An untouched field normally falls back to the operator
# override, then the environment. A credential group the organization touches does
# not fall back field by field, so its endpoint never receives the operator's
# secret. :mod:`tripl.services.orgs.org_settings_merge` holds the group, ceiling
# and fallback-policy rules.
ORG_FIELDS: frozenset[str] = frozenset(
    {
        "scan_row_limit_default",
        "metrics_row_limit_default",
        *EMAIL_FIELDS,
        *AI_CHAT_FIELDS,
        *EMBEDDING_FIELDS,
        *STORAGE_ORG_FIELDS,
    }
)


# Infrastructure fields restricted to platform admins: public URL, security,
# observability, and storage server paths. Operator storage buckets and limits
# are also admin-only via ``org_settings_service.OPERATOR_ALIAS_PLATFORM_FIELDS``.
OPERATOR_FIELDS: frozenset[str] = EDITABLE_FIELDS - ORG_FIELDS


def touches_operator_fields(changes: Mapping[str, Any]) -> bool:
    """Whether a flattened settings write sets any :data:`OPERATOR_FIELDS` field."""
    return not OPERATOR_FIELDS.isdisjoint(changes)


# Fields excluded from the startup apply below because they are resolved live
# per request instead. ``registration_mode`` gates POST /auth/register, and an
# owner closing registration on a public instance must take effect on the very
# next request — "on the next deploy" is not an acceptable latency for shutting
# a door. See ``get_registration_mode``.
LIVE_APPLIED_FIELDS: frozenset[str] = frozenset({"registration_mode"})


# Fields read directly off ``settings`` at import time (middleware, rate
# limiters, logging, ``/metrics``), applied at startup. None of these fields
# are in ``SECRET_FIELDS``, so no decryption is needed.
STARTUP_APPLIED_FIELDS: tuple[str, ...] = tuple(
    field
    for field in (*SECURITY_FIELDS, *STORAGE_FIELDS, *OBSERVABILITY_FIELDS)
    if field not in LIVE_APPLIED_FIELDS
)
