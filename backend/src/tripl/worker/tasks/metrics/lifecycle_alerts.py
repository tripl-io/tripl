"""Lifecycle alert candidates (GH #258).

The daily sunset watch (``lifecycle_findings``) records two event-lifecycle
problems: a deprecated event still receiving volume past its ``sunset_at``
(``sunset_overdue``) and a successor receiving no volume in the last 7 days
(``successor_silent``). This module turns every OPEN finding into one
``lifecycle`` alert candidate, which the per-run dispatch
(``dispatch._prepare_alert_deliveries``) routes through the same rule matcher,
``AlertRuleState`` send gate, cooldown and digest buffer as every other family.

PROJECT-GLOBAL, LIKE A CATALOG METRIC. A finding belongs to an event, not to a
scan, so EVERY config's run emits the same candidates and their alert states
live in the project-global partition (``scan_config_id`` NULL —
``dispatch._scope_partition_id``), exactly as a ``metric`` scope's do. All the
runs converge on one state row per (rule, finding); ``_claim_rule_state``'s
converging INSERT lets exactly one of them send, and the rest see a state whose
bucket is not newer. A multi-scan project therefore alerts once per finding,
and there is no anchor config whose creation or deletion could move the state
and re-send it. When a finding resolves it drops out of every run, the state
closes, and a later recurrence is a new incident.

The query and the mapping are ``services.alerting.candidates
.load_lifecycle_candidates``, shared with the rule replay.

``bucket`` is the finding's ``first_seen_at``, which does not move while the
finding stays open: the gate's "newer bucket AND cooldown elapsed" therefore
sends one alert per finding, never one per scan run.

The shared drift columns carry the context (``alert_templates.lifecycle_line``):
kind -> ``drift_type`` (``AlertDriftType.sunset_overdue`` / ``successor_silent``,
added to the native enum — without them the delivery INSERT
fails, a known trap), the event the message names -> ``drift_field``,
the rendered "<event> <what is wrong>" clause -> ``sample_value``. The
candidate's ``event_id`` is always the finding's (the DEPRECATED event), so
the alert links to the event whose lifecycle is being enforced; a silent
successor is named only in ``drift_field`` / ``sample_value``.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from tripl.alerting_matching import DriftAlertCandidate
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.candidates import load_lifecycle_candidates

logger = logging.getLogger(__name__)


def _get_lifecycle_candidates(
    session: Session,
    config: ScanConfig,
) -> dict[tuple[str, str], DriftAlertCandidate]:
    """One ``lifecycle`` candidate per open finding of ``config``'s project.

    Every config of the project returns the same candidates (see the module
    docstring for why that alerts once). Read-only. Never raises: a failure here
    is logged and yields nothing, so the lifecycle family can never sink the
    collection run that carries every other alert.
    """
    # The caller's pending ORM work is flushed OUTSIDE the guard: the query
    # below would autoflush it anyway, and a failure there is the caller's, not
    # a lifecycle failure to be swallowed.
    session.flush()
    try:
        # A SAVEPOINT, so a failed read (say, the findings table not migrated
        # yet) rolls back only itself: on Postgres a bare failed statement
        # aborts the whole transaction, and every later dispatch query with it.
        with session.begin_nested():
            candidates = load_lifecycle_candidates(session, config.project_id)
        return {(c.scope_type, c.scope_ref): c for c in candidates}
    except Exception:
        logger.exception("lifecycle alert candidates failed for scan config %s", config.id)
        return {}
