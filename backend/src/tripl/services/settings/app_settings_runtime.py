"""Runtime section of the runtime settings: public URL and row-limit defaults.

Sibling of :mod:`tripl.services.settings.app_settings_service`; callers import these
names directly from here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from tripl.services.settings.app_settings_core import build_service_values
from tripl.services.settings.app_settings_fields import RUNTIME_FIELDS


@dataclass(frozen=True)
class RuntimeConfig:
    app_base_url: str
    scan_row_limit_default: int
    metrics_row_limit_default: int


def env_runtime_config() -> RuntimeConfig:
    return build_runtime_config({})


def build_runtime_config(overrides: dict[str, Any]) -> RuntimeConfig:
    return _runtime_config_from(build_service_values(overrides))


def _runtime_config_from(values: Mapping[str, Any]) -> RuntimeConfig:
    return RuntimeConfig(**{field: values[field] for field in RUNTIME_FIELDS})
