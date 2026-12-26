"""One field catalogue feeds the env values, both settings payloads and the configs."""

from __future__ import annotations

from dataclasses import fields, replace
from typing import Any

import pytest

from tripl.config import Settings, settings
from tripl.schemas.app_settings import (
    OrgSettingsUpdate,
    OrgSettingsValues,
    ServiceSettingsResponse,
    ServiceSettingsUpdate,
)
from tripl.services.orgs import org_settings_service
from tripl.services.settings import app_settings_payload
from tripl.services.settings.app_settings_ai import AI_CONFIG_FIELDS, build_ai_config
from tripl.services.settings.app_settings_core import _ENV_BEFORE_STARTUP_APPLY, env_service_values
from tripl.services.settings.app_settings_email import build_email_config
from tripl.services.settings.app_settings_fields import (
    EDITABLE_FIELDS,
    EMAIL_FIELDS,
    FIELD_SECTIONS,
    ORG_FIELDS,
    PROMPT_DEFAULTS,
    REPORTED_FIELDS,
    RUNTIME_FIELDS,
    SECRET_FIELDS,
)
from tripl.services.settings.app_settings_runtime import build_runtime_config
from tripl.services.settings.app_settings_sources import resolve_settings
from tripl.services.settings.migration_status_service import UNKNOWN

_CONFIGURED_NAMES = {
    "ai_api_key": "ai_api_key_configured",
    "search_embedding_api_key": "search_embedding_api_key_configured",
    "smtp_password": "smtp_password_configured",
    "gcs_photo_credentials_json": "gcs_photo_credentials_configured",
}
_RESOLVED_ENV_FIELDS = {
    "smtp_security": Settings.resolved_smtp_security,
    "ai_api_key": Settings.resolved_ai_api_key,
    "search_embedding_api_key": Settings.resolved_search_embedding_api_key,
}


@pytest.fixture(autouse=True)
def _own_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for field in list(_ENV_BEFORE_STARTUP_APPLY):
        monkeypatch.delitem(_ENV_BEFORE_STARTUP_APPLY, field)


def _public(values: dict[str, Any]) -> dict[str, Any]:
    resolved = replace(resolve_settings({}, None), values=values)
    return app_settings_payload.public_service_settings(resolved, UNKNOWN)


def test_every_reported_field_has_its_env_value() -> None:
    values = env_service_values()

    assert set(values) == REPORTED_FIELDS
    for field, value in values.items():
        if field in PROMPT_DEFAULTS:
            assert value == PROMPT_DEFAULTS[field]
        elif field in _RESOLVED_ENV_FIELDS:
            assert value == _RESOLVED_ENV_FIELDS[field](settings), field
        elif field == "gcs_photo_credentials_json":
            assert value == ""
        else:
            assert value == getattr(settings, field), field


@pytest.mark.parametrize("field", sorted(set(Settings.model_fields) & EDITABLE_FIELDS))
def test_a_cleared_startup_override_reads_as_what_the_environment_held(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_ENV_BEFORE_STARTUP_APPLY, field, "from-the-environment")

    assert env_service_values()[field] == "from-the-environment"


@pytest.mark.parametrize("section", FIELD_SECTIONS)
def test_a_field_added_to_an_operator_section_is_in_the_payload(
    section: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(FIELD_SECTIONS, section, (*FIELD_SECTIONS[section], "probe"))
    resolved = resolve_settings({}, None)
    resolved = replace(
        resolved,
        values={**resolved.values, "probe": 7},
        sources={**resolved.sources, "probe": "env"},
    )

    payload = app_settings_payload.public_service_settings(resolved, UNKNOWN)

    assert payload[section]["probe"] == 7
    assert payload["sources"][f"{section}.probe"] == "env"


@pytest.mark.parametrize("section", org_settings_service.ORG_SECTIONS)
def test_a_field_added_to_an_organization_section_is_in_the_payload(
    section: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sections = org_settings_service.ORG_SECTIONS
    monkeypatch.setitem(sections, section, (*sections[section], "probe"))

    payload = org_settings_service._section_values({**env_service_values(), "probe": 7})

    assert payload[section]["probe"] == 7


def test_payload_sections_match_the_response_schemas() -> None:
    values = env_service_values()
    operator = _public(values)
    organization = org_settings_service._section_values(values)

    for payload, model, sections in (
        (operator, ServiceSettingsResponse, FIELD_SECTIONS),
        (organization, OrgSettingsValues, org_settings_service.ORG_SECTIONS),
    ):
        for section in sections:
            section_model = model.model_fields[section].annotation
            assert section_model is not None
            assert set(payload[section]) == set(section_model.model_fields), section


def test_update_schemas_accept_exactly_the_writable_fields() -> None:
    for model, writable in (
        (ServiceSettingsUpdate, EDITABLE_FIELDS),
        (OrgSettingsUpdate, ORG_FIELDS),
    ):
        accepted: set[str] = set()
        for info in model.model_fields.values():
            section_model = next(arg for arg in info.annotation.__args__ if arg is not type(None))
            accepted |= set(section_model.model_fields)
        assert accepted == writable


@pytest.mark.parametrize("secret", sorted(SECRET_FIELDS))
@pytest.mark.parametrize("stored", ["", "s3cr3t-value"])
def test_a_secret_is_only_ever_a_configured_flag(secret: str, stored: str) -> None:
    values = {**env_service_values(), secret: stored}
    name = _CONFIGURED_NAMES[secret]
    views = [(org_settings_service._section_values(values), org_settings_service.ORG_SECTIONS)]
    if secret in EDITABLE_FIELDS:
        views.append((_public(values), FIELD_SECTIONS))

    for payload, sections in views:
        section = next(key for key, members in sections.items() if secret in members)
        assert secret not in payload[section]
        assert payload[section][name] is bool(stored)
        assert "s3cr3t-value" not in str(payload)


def test_configs_carry_the_catalogue_values() -> None:
    overrides: dict[str, Any] = {
        "app_base_url": "https://tripl.example.com",
        "scan_row_limit_default": 11,
        "metrics_row_limit_default": 12,
        "smtp_host": "relay.example.com",
        "smtp_port": 2525,
        "smtp_security": "none",
        "ai_model": "probe-model",
        "ai_timeout_seconds": 13,
        "ask_system_prompt": "Be brief.",
    }
    expected = {**env_service_values(), **overrides}

    for config, names in (
        (build_runtime_config(overrides), RUNTIME_FIELDS),
        (build_email_config(overrides), EMAIL_FIELDS),
        (build_ai_config(overrides), AI_CONFIG_FIELDS),
    ):
        assert set(names) <= {field.name for field in fields(config)}
        assert {name: getattr(config, name) for name in names} == {
            name: expected[name] for name in names
        }
