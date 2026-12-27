"""Build ``lifecycle`` alert candidates from open ``lifecycle_findings``.

Uses ``services.alerting.candidates.load_lifecycle_candidates`` (shared with rule
replay). Findings are project-global: every scan config emits the same candidates and
shares the NULL ``scan_config_id`` partition (``rule_state_closing.scope_partition_id``), so
``_claim_rule_state`` sends once per finding. ``bucket`` is ``first_seen_at`` (constant
while open), so each finding alerts once. ``event_id`` is always the deprecated event.
``drift_field`` names the event the message is about: for ``successor_silent`` that is
the silent successor, so the two differ on purpose. ``sample_value`` holds the rendered
clause. ``drift_type`` holds the kind, which must exist in ``AlertDriftType`` or the
delivery insert fails.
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
    """Return one ``lifecycle`` candidate per open finding in ``config``'s project.

    Every config in the project emits the same candidates (shared project-global
    state ensures a single alert). Read-only and never raises so lifecycle errors
    cannot fail the collection run.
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
