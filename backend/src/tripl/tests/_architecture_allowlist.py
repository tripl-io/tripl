"""Violations ``test_architecture.py`` tolerates. Delete entries; never add one."""

TOP_LEVEL_VIOLATIONS: frozenset[str] = frozenset(
    {
        "tripl.anomaly_context -> tripl.services.scans.source_freshness",
        "tripl.core.adapters.registry -> tripl.crypto",
        "tripl.core.demo_warehouse.connection -> tripl.tenancy",
        "tripl.middleware.body_limit -> tripl.services.events.event_photo_service",
        "tripl.middleware.security_headers -> tripl.services.orgs.org_storage_csp",
        "tripl.models -> tripl.extensions",
        "tripl.schemas.app_settings -> tripl.services.settings.app_settings_fields",
        "tripl.schemas.auth -> tripl.tenancy",
        "tripl.schemas.docs -> tripl.services.docs.docs_paths",
        "tripl.schemas.health -> tripl.services.events.health_weights",
        "tripl.schemas.project_anomaly_settings -> tripl.services.signals.holiday_calendar",
    }
)

DEFERRED_VIOLATIONS: frozenset[str] = frozenset(
    {
        "tripl.tenancy -> tripl.api.deps",
        "tripl.tenancy -> tripl.services.orgs.org_resolution",
    }
)

CYCLE_MEMBERS: frozenset[str] = frozenset(
    {
        "tripl.api.deps",
        "tripl.services.accounts.email_verification_service",
        "tripl.services.orgs.org_resolution",
        "tripl.tenancy",
    }
)
