"""Which findings an alert rule matches: thresholds for metrics, scope gates for drifts."""

import uuid
from datetime import UTC, datetime

from tripl.tests._alert_world import _build_anomaly, _build_rule


def test_a_spike_from_a_zero_baseline_clears_a_percent_threshold() -> None:
    """A relative threshold has nothing to divide by at a zero baseline.

    The old fallback scored it 0% — the largest possible relative move reported
    as the smallest. Harmless while the default threshold was 0, silencing once
    it became 100: a scope resuming after an outage, or an event firing for the
    first time, matched no rule with a percent threshold. The mirror case makes
    the asymmetry plain, so it is asserted alongside.
    """
    from tripl.alerting_matching import rule_matches_anomaly

    base = datetime(2026, 5, 1, 12, tzinfo=UTC)
    rule = _build_rule(min_percent_delta=100)

    appeared = _build_anomaly(base, actual_count=40, expected_count=0.0)
    assert rule_matches_anomaly(rule, appeared) is True

    # The mirror: gone to zero from a real baseline is exactly 100% and alerts.
    went_dark = _build_anomaly(base, direction="drop", actual_count=0, expected_count=40.0)
    assert rule_matches_anomaly(rule, went_dark) is True

    # No baseline and no movement is not an event.
    nothing = _build_anomaly(base, actual_count=0, expected_count=0.0)
    assert rule_matches_anomaly(rule, nothing) is False


def test_a_fractional_baseline_below_one_keeps_its_full_percent() -> None:
    """Why the zero case is not fixed with a divisor floor of 1.

    Catalog metrics reach the numeric thresholds with fractional values, gated
    only at 1e-6. Scoring them against ``max(expected, 1)`` — the divisor the
    UI's relative effect uses, which assumes counts — would turn this 350% into
    70% and drop it under the very threshold the fix is about.
    """
    from tripl.alerting_matching import rule_matches_anomaly

    ratio = _build_anomaly(
        datetime(2026, 5, 1, 12, tzinfo=UTC),
        scope_type="metric",
        actual_count=0.9,
        expected_count=0.2,
    )

    assert rule_matches_anomaly(_build_rule(include_metrics=True, min_percent_delta=300), ratio)
    assert not rule_matches_anomaly(_build_rule(include_metrics=True, min_percent_delta=400), ratio)


def test_schema_drift_rule_matching_uses_scope_gate_not_metric_thresholds() -> None:
    from tripl.alerting_matching import SchemaDriftAlertCandidate, rule_matches_anomaly

    candidate = SchemaDriftAlertCandidate(
        id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        scope_type="schema",
        scope_ref=str(uuid.uuid4()),
        event_id=None,
        event_type_id=uuid.uuid4(),
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="spike",
        actual_count=1,
        expected_count=0,
        drift_field="payload.extra",
        drift_type="new_field",
        sample_value="TASK-123",
    )

    disabled_rule = _build_rule(include_schema_drifts=False)
    assert rule_matches_anomaly(disabled_rule, candidate) is False

    enabled_rule = _build_rule(
        include_schema_drifts=True,
        min_percent_delta=999,
        min_absolute_delta=999,
        min_expected_count=999,
    )
    assert rule_matches_anomaly(enabled_rule, candidate) is True


def test_distribution_drift_rule_matching_uses_scope_gate_not_metric_thresholds() -> None:
    from tripl.alerting_matching import (
        SCOPE_DISTRIBUTION_DRIFT,
        DistributionDriftAlertCandidate,
        rule_matches_anomaly,
    )

    candidate = DistributionDriftAlertCandidate(
        id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        scope_type=SCOPE_DISTRIBUTION_DRIFT,
        scope_ref="distribution-scope",
        event_id=None,
        event_type_id=uuid.uuid4(),
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="spike",
        actual_count=1000,
        expected_count=1000,
        drift_field="platform",
        drift_type="distribution_shift",
        sample_value="psi=0.400; ios 50.0%->90.0%",
    )

    disabled_rule = _build_rule(include_distribution_drifts=False)
    assert rule_matches_anomaly(disabled_rule, candidate) is False

    enabled_rule = _build_rule(
        include_distribution_drifts=True,
        min_percent_delta=999,
        min_absolute_delta=999,
        min_expected_count=999,
    )
    assert rule_matches_anomaly(enabled_rule, candidate) is True


def test_release_regression_rule_matching_uses_scope_gate_not_metric_thresholds() -> None:
    from tripl.alerting_matching import (
        SCOPE_RELEASE_REGRESSION,
        DriftAlertCandidate,
        rule_matches_anomaly,
    )

    candidate = DriftAlertCandidate(
        id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        scope_type=SCOPE_RELEASE_REGRESSION,
        scope_ref=str(uuid.uuid4()),
        event_id=uuid.uuid4(),
        event_type_id=None,
        bucket=datetime(2026, 5, 1, 12, tzinfo=UTC),
        direction="drop",
        actual_count=0,
        expected_count=200.0,
        drift_field="2.1.0",
        drift_type="missing",
        sample_value="2.0.0",
    )

    # Gated by the dedicated include_release_regressions opt-in (not the generic
    # event toggles), and the analyzer's own gates mean numeric thresholds are
    # skipped.
    assert rule_matches_anomaly(_build_rule(include_release_regressions=False), candidate) is False
    # Generic event rules must NOT pick up regressions on their own.
    assert (
        rule_matches_anomaly(
            _build_rule(include_events=True, include_release_regressions=False), candidate
        )
        is False
    )

    enabled_rule = _build_rule(
        include_release_regressions=True,
        notify_on_drop=True,
        min_percent_delta=999,
        min_absolute_delta=999,
        min_expected_count=999,
    )
    assert rule_matches_anomaly(enabled_rule, candidate) is True

    # Nor the direction gates: a regression is stored as a drop, but a rule that
    # asked for regressions gets them with Drops off.
    no_drop_rule = _build_rule(include_release_regressions=True, notify_on_drop=False)
    assert rule_matches_anomaly(no_drop_rule, candidate) is True
