"""Check project-wide whether drift alert scopes have any source data.

Answers only whether ``variable_value_drift`` or ``distribution_drift`` has
configured inputs or collected rows that candidate loaders can pick up, not
whether a rule will fire. Kept separate from ``alerting_monitors`` as a
read-side aggregation decorating monitor responses.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.drift_activity import ACTIVE_DRIFT_STATUSES, retention_cutoff
from tripl.core.drift_ownership import VALUE_DRIFT_SCANS, current_owner_clause
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import DistributionDriftBand
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan
from tripl.schemas.alerting import AlertScopeReadiness


def _documents_values(column: sa.SQLColumnExpression[list[str] | None]) -> sa.ColumnElement[bool]:
    """Return a SQL predicate testing whether a JSON list column is non-empty.

    Casts ``sa.JSON`` to ``sa.Text`` instead of using ``!= []`` (unsupported on
    PostgreSQL ``json``) or ``json_array_length`` (raises on non-array scalars).
    Errs toward True on unusual formatting so readiness does not false-warn.
    """
    return sa.cast(column, sa.Text).not_in(("[]", "null"))


async def load_scope_readiness(
    session: AsyncSession,
    project_id: uuid.UUID,
) -> AlertScopeReadiness:
    """Return whether each drift scope has configured inputs or collected rows.

    Runs one read-only SELECT of indexed EXISTS probes so polling the monitors
    summary stays cheap and never writes. Mirrors both configured inputs and
    existing rows that candidate builders would pick up.
    """
    # Read-only, deliberately: ``plan_branch_lookup.ensure_main_branch_id``
    # CREATES the branch when it is missing, and this path is a GET. A project
    # with no main branch yields a NULL here, the ``branch_id ==`` comparisons
    # below match nothing, and readiness comes back False — which is the honest
    # answer, since a project with no main branch has no variables to document.
    main_branch = (
        sa.select(PlanBranch.id)
        .where(
            PlanBranch.project_id == project_id,
            PlanBranch.kind == BranchKind.main.value,
        )
        .limit(1)
        .scalar_subquery()
    )

    # Detection reads the MAIN branch only (core/analyzers/event_generator.py
    # resolves it before calling the detector), and skips variables tombstoned
    # out of scans (core/analyzers/_event_generator_variables.py) — an excluded
    # variable never enters the context map, so its documented list can never
    # produce a drift however full it is.
    documented_globally = (
        sa.select(sa.literal(1))
        .select_from(Variable)
        .where(
            Variable.project_id == project_id,
            Variable.branch_id == main_branch,
            Variable.excluded_from_scans.is_(False),
            _documents_values(Variable.allowed_values),
        )
        .exists()
    )
    # A per-event override REPLACES the variable's global list rather than
    # extending it (models/variable_event_value_override.py), so either source
    # alone is enough to give the scope something to drift against.
    documented_per_event = (
        sa.select(sa.literal(1))
        .select_from(VariableEventValueOverride)
        .join(Variable, Variable.id == VariableEventValueOverride.variable_id)
        .where(
            VariableEventValueOverride.project_id == project_id,
            VariableEventValueOverride.branch_id == main_branch,
            Variable.excluded_from_scans.is_(False),
            _documents_values(VariableEventValueOverride.values),
        )
        .exists()
    )
    # Existing drift rows survive emptying documented value lists, so check them
    # with ``load_variable_value_drift_candidates``'s filters (active status,
    # retention cutoff, current owning scan, non-excluded variable). Snooze expiry
    # is omitted intentionally because readiness asks "ever", not "right now".
    cutoff = retention_cutoff()
    value_drift_collected = (
        sa.select(sa.literal(1))
        .select_from(VariableValueDrift)
        .join(Variable, Variable.id == VariableValueDrift.variable_id)
        .where(
            VariableValueDrift.project_id == project_id,
            sa.select(sa.literal(1))
            .select_from(VariableValueDriftScan)
            .join(ScanConfig, ScanConfig.id == VariableValueDriftScan.scan_config_id)
            .where(
                VariableValueDriftScan.variable_value_drift_id == VariableValueDrift.id,
                ScanConfig.project_id == project_id,
                current_owner_clause(VALUE_DRIFT_SCANS),
            )
            .exists(),
            Variable.excluded_from_scans.is_(False),
            VariableValueDrift.status.in_(ACTIVE_DRIFT_STATUSES),
            VariableValueDrift.detected_at >= cutoff,
        )
        .exists()
    )

    distribution_configured = (
        sa.select(sa.literal(1))
        .select_from(ScanConfig)
        .where(
            ScanConfig.project_id == project_id,
            _documents_values(ScanConfig.distribution_drift_fields),
        )
        .exists()
    )
    # Rows count on their own: seeded demos have rows but no
    # ``distribution_drift_fields``. Keep the ``significant`` band filter of
    # ``load_distribution_drift_candidates``: quieter buckets are stored too but never
    # alert. Dispatch also requires ``LiveRows.settled_drift_bucket``. That is left out
    # because it needs an aggregate per scan on a polled GET, so a project whose only
    # significant row is old reads as ready.
    distribution_collected = (
        sa.select(sa.literal(1))
        .select_from(DistributionDrift)
        .where(
            DistributionDrift.scan_config_id.in_(
                sa.select(ScanConfig.id).where(ScanConfig.project_id == project_id)
            ),
            DistributionDrift.band == DistributionDriftBand.significant.value,
        )
        .exists()
    )

    variable_value_drift, distribution_drift = (
        await session.execute(
            sa.select(
                sa.or_(documented_globally, documented_per_event, value_drift_collected),
                sa.or_(distribution_configured, distribution_collected),
            )
        )
    ).one()
    return AlertScopeReadiness(
        variable_value_drift=bool(variable_value_drift),
        distribution_drift=bool(distribution_drift),
    )
