"""Pure merge rules combining operator effective settings with organization overrides.

- Credential groups (AI, SMTP, embeddings, storage) are atomic. Once an org sets
  any member, its unset members take built-in defaults (empty for secrets), never
  the operator's values: the operator's key must not reach the org's server.
- Untouched groups inherit from the operator unless
  ``ORG_SETTINGS_OPERATOR_FALLBACK=none`` disables them (and forces
  :data:`GROUP_SWITCHES` off); ``STORAGE_GROUP`` always inherits under an
  org-isolated ``orgs/{id}/`` prefix.
- Other unset fields inherit from the operator whatever the fallback policy, except
  that switch.
- :data:`CEILING_FIELDS` clamp org values to the operator's effective limit.
- :data:`NARROWING_FIELDS` intersect org allow-lists with the operator's list.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

#: The AI chat endpoint and what authenticates against it. ``ai_model`` is part
#: of it: a model name only means something on the endpoint that serves it.
AI_ENDPOINT_GROUP: tuple[str, ...] = ("ai_base_url", "ai_api_key", "ai_model")
#: The SMTP relay, its credentials and the sender it accepts.
SMTP_GROUP: tuple[str, ...] = (
    "smtp_host",
    "smtp_port",
    "smtp_security",
    "smtp_username",
    "smtp_password",
    "smtp_from_address",
)
#: Search-embedding endpoint, key, and model defining the vector space
#: (``embedding_service.embedding_provenance``). Grouped so an org pointing
#: embeddings at its own server never receives the operator's key.
EMBEDDING_GROUP: tuple[str, ...] = (
    "search_embedding_provider",
    "search_embedding_model",
    "search_embedding_base_url",
    "search_embedding_api_key",
)
#: Photo storage backend, GCS bucket, service-account JSON, and URL settings.
#: Grouped so an org naming its own bucket never uses the operator's credentials.
#: Server paths (``photo_local_dir``, ``gcs_photo_credentials_path``) are operator-only.
STORAGE_GROUP: tuple[str, ...] = (
    "photo_storage_backend",
    "gcs_photo_bucket",
    "gcs_photo_credentials_json",
    "gcs_photo_public",
    "gcs_photo_signed_url_ttl_seconds",
)
CREDENTIAL_GROUPS: tuple[tuple[str, ...], ...] = (
    AI_ENDPOINT_GROUP,
    SMTP_GROUP,
    EMBEDDING_GROUP,
    STORAGE_GROUP,
)
#: Groups inherited whole whatever ``ORG_SETTINGS_OPERATOR_FALLBACK`` says.
#: Withholding storage would leave an organization without photos. Inheriting it
#: sends no operator credential to a server the organization chose.
POLICY_EXEMPT_GROUPS: frozenset[tuple[str, ...]] = frozenset({STORAGE_GROUP})

#: A group's on/off switch, forced off when the fallback policy withholds the
#: group: an organization with no endpoint of its own under
#: ``ORG_SETTINGS_OPERATOR_FALLBACK=none`` has semantic search OFF (lexical
#: search is unaffected), rather than "on" with no endpoint — which would leave
#: every new search document ``pending`` for a worker that can never embed it.
GROUP_SWITCHES: dict[tuple[str, ...], str] = {EMBEDDING_GROUP: "search_embeddings_enabled"}

#: Org values for these are clamped to the operator's effective value.
CEILING_FIELDS: tuple[str, ...] = (
    "ai_timeout_seconds",
    "ai_max_output_tokens",
    "scan_row_limit_default",
    "metrics_row_limit_default",
    "photo_max_size_mb",
)

#: Comma-separated allow-lists intersected with the operator's list (case-insensitive).
NARROWING_FIELDS: tuple[str, ...] = ("photo_allowed_mime",)

#: Hosts an organization can point tripl at. An organization-set value (every
#: organization scope, hosted or self-hosted) is refused when it is (or resolves
#: to) a private address, at save and at use.
GUARDED_HOST_FIELDS: tuple[str, ...] = ("ai_base_url", "smtp_host", "search_embedding_base_url")

#: Blanked, not defaulted, when a group is disabled by policy: the addresses.
_DISABLED_BLANK_FIELDS = frozenset(
    {
        "ai_base_url",
        "smtp_host",
        "smtp_username",
        "smtp_from_address",
        "search_embedding_base_url",
    }
)

#: Where an organization's value came from, before it is mapped onto the
#: public ``SettingSource`` (which also names the operator's own sources).
Provenance = Literal["org", "inherited", "group_default", "disabled"]


@dataclass(frozen=True)
class OrgMerge:
    values: dict[str, Any]
    provenance: dict[str, Provenance]
    #: The guarded host fields whose value the ORGANIZATION supplied.
    org_hosts: frozenset[str]


def split_list(value: Any) -> list[str]:
    """Normalize a comma-separated allow-list to lowercase non-empty items."""
    return [item.strip().lower() for item in str(value or "").split(",") if item.strip()]


def narrow_list(org_value: Any, operator_value: Any) -> str:
    """The organization's list, keeping only what the operator's list allows."""
    allowed = set(split_list(operator_value))
    kept: list[str] = []
    for item in split_list(org_value):
        if item in allowed and item not in kept:
            kept.append(item)
    return ",".join(kept)


def _blank(field: str, secret_fields: frozenset[str], code_default: Callable[[str], Any]) -> Any:
    if field in secret_fields:
        return ""
    return code_default(field)


def merge_org_values(
    base: Mapping[str, Any],
    org_values: Mapping[str, Any],
    *,
    org_fields: frozenset[str],
    secret_fields: frozenset[str],
    inherit_groups: bool,
    code_default: Callable[[str], Any],
) -> OrgMerge:
    """The organization's effective values; see the module docstring for the rules.

    ``base`` is the operator's effective value of EVERY field; ``org_values``
    holds only what the organization stored, already decrypted and restricted
    to ``org_fields``. ``code_default`` returns a field's built-in default.
    """
    values = dict(base)
    provenance: dict[str, Provenance] = {}
    grouped: set[str] = set()

    for group in CREDENTIAL_GROUPS:
        members = [field for field in group if field in org_fields]
        grouped.update(members)
        if any(field in org_values for field in members):
            for field in members:
                if field in org_values:
                    values[field] = org_values[field]
                    provenance[field] = "org"
                else:
                    values[field] = _blank(field, secret_fields, code_default)
                    provenance[field] = "group_default"
        elif inherit_groups or group in POLICY_EXEMPT_GROUPS:
            for field in members:
                provenance[field] = "inherited"
        else:
            for field in members:
                # The address blank as well as the secret: an endpoint with no
                # credential is still somewhere tripl would talk to.
                values[field] = (
                    ""
                    if field in _DISABLED_BLANK_FIELDS
                    else _blank(field, secret_fields, code_default)
                )
                provenance[field] = "disabled"

    for field in org_fields - grouped:
        if field in org_values:
            values[field] = org_values[field]
            provenance[field] = "org"
        else:
            provenance[field] = "inherited"

    for group, switch in GROUP_SWITCHES.items():
        if switch in org_fields and any(provenance.get(f) == "disabled" for f in group):
            values[switch] = False
            provenance[switch] = "disabled"

    for field in CEILING_FIELDS:
        if provenance.get(field) == "org":
            values[field] = min(int(values[field]), int(base[field]))

    for field in NARROWING_FIELDS:
        if provenance.get(field) == "org":
            values[field] = narrow_list(values[field], base[field])

    org_hosts = frozenset(
        field for field in GUARDED_HOST_FIELDS if provenance.get(field) == "org" and values[field]
    )
    return OrgMerge(values=values, provenance=provenance, org_hosts=org_hosts)
