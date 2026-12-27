import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from tripl.schemas.integers import INT32_MAX
from tripl.services.signals.holiday_calendar import is_supported_country


class AnomalySettingsDraft(BaseModel):
    """The detector knobs a dry run can try, with the bounds a real save enforces.

    ``ProjectAnomalySettingsUpdate`` extends this class, so the two cannot drift:
    a draft the dry run accepts is a patch the settings PATCH accepts.
    """

    detect_project_total: bool | None = None
    detect_event_types: bool | None = None
    detect_events: bool | None = None
    detect_metrics: bool | None = None
    baseline_window_buckets: int | None = Field(None, ge=1, le=INT32_MAX)
    min_history_buckets: int | None = Field(None, ge=1, le=INT32_MAX)
    sigma_threshold: float | None = Field(None, ge=0.1)
    min_expected_count: int | None = Field(None, ge=0, le=INT32_MAX)


class ProjectAnomalySettingsUpdate(AnomalySettingsDraft):
    anomaly_detection_enabled: bool | None = None
    # Capped at 30 days: beyond that the "open signal" count stops describing
    # anything current, and the latest-scan horizon (max(window, 3 x interval))
    # already covers long scan intervals.
    recent_signal_window_hours: int | None = Field(None, ge=1, le=720)
    # Wall-clock wait before scoring a bucket; 0 scores it immediately. Capped at
    # 24h because the wait also delays detection by as much. It must stay below
    # ``recent_signal_window_hours``: ``project_anomaly_settings_service`` checks
    # that on the merged settings, because a patch may carry only one of the two.
    anomaly_ingestion_settling_minutes: int | None = Field(None, ge=0, le=1440)
    # ISO 3166-1 alpha-2 country code from ``GET .../holiday-countries``, or
    # ``None`` to disable public holiday planned events.
    holiday_country: str | None = Field(None, min_length=2, max_length=2)

    @field_validator("holiday_country")
    @classmethod
    def _check_country(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.upper()
        if not is_supported_country(code):
            raise ValueError("holiday_country must be a country with a holiday calendar")
        return code


def settling_window_conflict(
    *,
    settling_minutes: int,
    recent_window_hours: int,
) -> str | None:
    """Return an error when ``settling_minutes`` reaches ``recent_window_hours``.

    The newest scored anomaly would already be outside the open-signal window, so
    the Anomalies page reads zero while alerts still fire. Refused, not clamped:
    clamping would rewrite an operator's value. Ignores scan intervals even though
    this refuses some harmless daily-scan setups: a later scan edit could otherwise
    invalidate stored settings that nothing re-checks.
    """
    window_minutes = recent_window_hours * 60
    if settling_minutes < window_minutes:
        return None
    return (
        f"Ingestion settling ({settling_minutes} min) must stay below the open signal "
        f"window ({recent_window_hours}h = {window_minutes} min). A bucket held back "
        "that long is already outside the window by the time it is scored, so every "
        "signal on this project would read as closed on the Anomalies page while "
        "alerts kept firing. Lower the settling allowance or raise the window."
    )


class ProjectAnomalySettingsResponse(BaseModel):
    """A project's detection settings.

    A project that never saved them has no row: it reads the defaults, and
    ``id``, ``created_at`` and ``updated_at`` are null until the first save.
    """

    id: uuid.UUID | None = None
    project_id: uuid.UUID
    anomaly_detection_enabled: bool
    detect_project_total: bool
    detect_event_types: bool
    detect_events: bool
    detect_metrics: bool
    baseline_window_buckets: int
    min_history_buckets: int
    sigma_threshold: float
    min_expected_count: int
    recent_signal_window_hours: int
    anomaly_ingestion_settling_minutes: int
    holiday_country: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class AnomalyScopeOverrideResponse(BaseModel):
    """One scope the false-positive ratchet has made stricter.

    ``sigma_threshold`` / ``min_expected_count`` are ABSOLUTE and replace the
    project settings above for this scope only. Deleting the override is the
    undo — the scope falls straight back to the project values.
    """

    id: uuid.UUID
    # NULL for ``metric`` scopes: catalog metric series are project-global.
    scan_config_id: uuid.UUID | None
    scan_config_name: str | None = None
    scope_type: str
    scope_ref: str
    scope_name: str
    sigma_threshold: float
    min_expected_count: int
    false_positive_count: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AnomalyScopeOverrideListResponse(BaseModel):
    items: list[AnomalyScopeOverrideResponse]
    total: int
