"""Violations ``test_architecture.py`` tolerates. Delete entries; never add one."""

TOP_LEVEL_VIOLATIONS: frozenset[str] = frozenset(
    {
        "tripl.anomaly_context -> tripl.services.source_freshness",
        "tripl.core.adapters.registry -> tripl.crypto",
        "tripl.core.demo_warehouse.connection -> tripl.tenancy",
        "tripl.middleware.body_limit -> tripl.services.event_photo_service",
        "tripl.middleware.security_headers -> tripl.services.org_storage_csp",
        "tripl.models -> tripl.extensions",
        "tripl.schemas.app_settings -> tripl.services._app_settings_fields",
        "tripl.schemas.auth -> tripl.tenancy",
        "tripl.schemas.docs -> tripl.services.docs_paths",
        "tripl.schemas.health -> tripl.services.health_weights",
        "tripl.schemas.project_anomaly_settings -> tripl.services.holiday_calendar",
    }
)

DEFERRED_VIOLATIONS: frozenset[str] = frozenset(
    {
        "tripl.tenancy -> tripl.api.deps",
        "tripl.tenancy -> tripl.services.org_resolution",
    }
)

CYCLE_MEMBERS: frozenset[str] = frozenset(
    {
        "tripl.api.deps",
        "tripl.services.email_verification_service",
        "tripl.services.org_resolution",
        "tripl.tenancy",
    }
)
