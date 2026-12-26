"""Rule simulation: cooldowns, percent metrics, project-wide metrics and unsaved overrides."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.models.data_source import DataSource
from tripl.models.project_anomaly_settings import (
    DEFAULT_SIGMA_THRESHOLD,
)
from tripl.models.scan_config import ScanConfig
from tripl.tests._alert_world import _build_anomaly, _build_rule, _metric_scope_delivery_item
from tripl.tests.conftest import TestSessionLocal


def test_simulate_rule_firings_applies_cooldown_per_scope() -> None:
    from tripl.alerting_matching import simulate_rule_firings

    rule = _build_rule(cooldown_minutes=60)
    scope_a = str(uuid.uuid4())
    scope_b = str(uuid.uuid4())
    base = datetime(2026, 5, 1, 12, tzinfo=UTC)
    # One scan for every anomaly, stated explicitly: the cooldown partition
    # includes the scan, so the ``_ANY_SCAN_CONFIG`` default
    # would give each of these its own clock and admit all four.
    scan = uuid.uuid4()

    anomalies = [
        # Scope A: 3 anomalies at 0, 30min, 90min → cooldown=60min admits 1st and 3rd.
        _build_anomaly(base, scope_ref=scope_a, scan_config_id=scan),
        _build_anomaly(base.replace(hour=12, minute=30), scope_ref=scope_a, scan_config_id=scan),
        _build_anomaly(base.replace(hour=14), scope_ref=scope_a, scan_config_id=scan),
        # Scope B: independent cooldown — 1 anomaly admitted.
        _build_anomaly(base.replace(hour=12, minute=15), scope_ref=scope_b, scan_config_id=scan),
    ]

    fired = simulate_rule_firings(rule, anomalies)
    fired_keys = [(a.scope_ref, a.bucket) for a in fired]
    assert fired_keys == [
        (scope_a, base),
        (scope_b, base.replace(hour=12, minute=15)),
        (scope_a, base.replace(hour=14)),
    ]


def test_simulate_rule_firings_skips_scope_disabled_by_rule() -> None:
    from tripl.alerting_matching import simulate_rule_firings

    rule = _build_rule(include_events=False, cooldown_minutes=0)
    base = datetime(2026, 5, 1, 12, tzinfo=UTC)

    anomalies = [
        _build_anomaly(base, scope_type="event"),
        _build_anomaly(base, scope_type="event_type"),
    ]
    fired = simulate_rule_firings(rule, anomalies)
    assert [a.scope_type for a in fired] == ["event_type"]


def test_simulator_renders_same_percent_values_as_worker() -> None:
    """Shared-predicates parity: preview and live send must show identical
    numbers for the same percent metric."""
    from tripl.alert_templates import get_default_items_template, render_alert_template
    from tripl.schemas.alerting import SimulatedRuleFiring
    from tripl.services.alerting_rendering import render_firing_item
    from tripl.worker.tasks.alerts_messages import ItemFacts, _build_item_template_context

    metric_id = str(uuid.uuid4())
    bucket = datetime(2026, 5, 1, 12, tzinfo=UTC)
    template = get_default_items_template("plain")

    firing = SimulatedRuleFiring(
        anomaly_id=uuid.uuid4(),
        scope_type="metric",
        scope_ref=metric_id,
        scope_name="Signup CR",
        event_type_id=None,
        event_id=None,
        bucket=bucket,
        direction="spike",
        actual_count=0.083,
        expected_count=0.04,
        absolute_delta=0.043,
        percent_delta=100.0,
    )
    simulated = render_firing_item(
        firing,
        message_format="plain",
        items_template=template,
        metric_unit="%",
    )

    item = _metric_scope_delivery_item(
        scope_ref=metric_id, actual=0.083, expected=0.04, delta=0.043
    )
    item.bucket = bucket
    live = render_alert_template(
        template,
        _build_item_template_context(
            item, message_format="plain", facts=ItemFacts(metric_unit="%")
        ),
    ).rstrip()

    assert "actual=8.3%" in simulated
    assert "expected=4%" in simulated
    assert "delta=4.3%" in simulated
    assert simulated == live


@pytest.mark.asyncio
async def test_alert_rule_simulate_endpoint(client: AsyncClient) -> None:
    from datetime import timedelta

    from tripl.models.metric_anomaly import MetricAnomaly

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Sim", "slug": "alert-sim"},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    destination_resp = await client.post(
        "/api/v1/projects/alert-sim/alert-destinations",
        json={
            "type": "slack",
            "name": "Sim Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/sim",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/alert-sim/alert-destinations/{destination_id}/rules",
        json={
            "name": "Sim Rule",
            "enabled": True,
            "include_project_total": True,
            "include_event_types": True,
            "include_events": True,
            "notify_on_spike": True,
            "notify_on_drop": True,
            "min_percent_delta": 0,
            "min_absolute_delta": 0,
            "min_expected_count": 0,
            "cooldown_minutes": 60,
            "filters": [],
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    now = datetime.now(UTC)
    scope_ref = str(uuid.uuid4())
    async with TestSessionLocal() as session, session.begin():
        data_source = DataSource(
            id=uuid.uuid4(),
            name="ds",
            db_type="clickhouse",
            host="h",
            port=8123,
            database_name="d",
            username="u",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        scan = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="sc",
            base_query="SELECT 1",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add(scan)
        await session.flush()
        # 4 anomalies, 0/15/30/60 min apart. Cooldown=60min admits #0 and #3.
        for offset_min in (0, 15, 30, 60):
            session.add(
                MetricAnomaly(
                    id=uuid.uuid4(),
                    scan_config_id=scan.id,
                    scope_type="event",
                    scope_ref=scope_ref,
                    event_id=None,
                    event_type_id=None,
                    bucket=now - timedelta(days=1) + timedelta(minutes=offset_min),
                    notification_timing="unconfirmed" if offset_min == 15 else "immediate",
                    actual_count=200,
                    expected_count=20.0,
                    stddev=1.0,
                    z_score=10.0,
                    direction="spike",
                )
            )

    resp = await client.post(
        f"/api/v1/projects/alert-sim/alert-destinations/"
        f"{destination_id}/rules/{rule_id}/simulate?days=7"
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["anomalies_considered"] == 4
    assert payload["matched_before_cooldown"] == 4
    assert len(payload["firings"]) == 2
    assert payload["noisy"] is False
    assert payload["rule_id"] == rule_id
    # Preview attached: rendered_message exists and per-firing rendered_item too.
    assert payload["cooldown_minutes_used"] == 60
    assert payload["cooldown_minutes_saved"] == 60
    assert isinstance(payload["rendered_message"], str)
    assert payload["rendered_message"]
    assert all(
        isinstance(f["rendered_item"], str) and f["rendered_item"] for f in payload["firings"]
    )

    # Unsaved confirmation applies to the draft alone, before cooldown.
    draft = await client.post(
        f"/api/v1/projects/alert-sim/alert-destinations/"
        f"{destination_id}/rules/{rule_id}/simulate?days=7&cooldown_minutes_override=0",
        json={"confirm_hourly_anomalies": True},
    )
    assert draft.status_code == 200
    assert draft.json()["matched_before_cooldown"] == 3
    assert len(draft.json()["firings"]) == 3

    # Cooldown override = 0 disables grouping, so every anomaly fires.
    resp_zero = await client.post(
        f"/api/v1/projects/alert-sim/alert-destinations/"
        f"{destination_id}/rules/{rule_id}/simulate"
        f"?days=7&cooldown_minutes_override=0"
    )
    assert resp_zero.status_code == 200
    payload_zero = resp_zero.json()
    assert payload_zero["cooldown_minutes_used"] == 0
    assert payload_zero["cooldown_minutes_saved"] == 60
    assert len(payload_zero["firings"]) == 4

    # Cooldown override well above the spacing collapses everything to one firing.
    resp_long = await client.post(
        f"/api/v1/projects/alert-sim/alert-destinations/"
        f"{destination_id}/rules/{rule_id}/simulate"
        f"?days=7&cooldown_minutes_override=600"
    )
    assert resp_long.status_code == 200
    payload_long = resp_long.json()
    assert payload_long["cooldown_minutes_used"] == 600
    assert len(payload_long["firings"]) == 1


@pytest.mark.asyncio
async def test_alert_rule_simulate_renders_percent_metric_values(client: AsyncClient) -> None:
    """Simulate resolves the metric's unit ('%') with one batched query and
    previews the same ×100 values the live worker would send."""
    from tripl.models.metric_anomaly import MetricAnomaly
    from tripl.models.metric_definition import MetricDefinition

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Sim Pct", "slug": "alert-sim-pct"},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    destination_resp = await client.post(
        "/api/v1/projects/alert-sim-pct/alert-destinations",
        json={
            "type": "slack",
            "name": "Sim Pct Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/simpct",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/alert-sim-pct/alert-destinations/{destination_id}/rules",
        json={
            "name": "Percent Metric Rule",
            "enabled": True,
            "include_project_total": False,
            "include_event_types": False,
            "include_events": False,
            "include_metrics": True,
            "notify_on_spike": True,
            "notify_on_drop": True,
            "min_percent_delta": 0,
            "min_absolute_delta": 0,
            "min_expected_count": 0,
            "cooldown_minutes": 60,
            "filters": [],
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    now = datetime.now(UTC)
    async with TestSessionLocal() as session, session.begin():
        data_source = DataSource(
            id=uuid.uuid4(),
            name="ds-pct",
            db_type="clickhouse",
            host="h",
            port=8123,
            database_name="d",
            username="u",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        scan = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="sc-pct",
            base_query="SELECT 1",
            cardinality_threshold=100,
            interval="1h",
        )
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project_id,
            name="conversion_rate",
            display_name="Conversion Rate",
            kind="sql",
            config={},
            data_source_id=data_source.id,
            interval="1h",
            status="active",
            unit="%",
        )
        session.add_all([scan, metric])
        await session.flush()
        # NOTE: live metric-scope anomalies are project-global (NULL
        # scan_config_id); the simulator window query joins scan_configs, so
        # anchor on the scan to surface this anomaly in the window.
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=scan.id,
                scope_type="metric",
                scope_ref=str(metric.id),
                event_id=None,
                event_type_id=None,
                bucket=now - timedelta(days=1),
                actual_count=0.08,
                expected_count=0.04,
                stddev=0.01,
                z_score=4.0,
                direction="spike",
            )
        )

    resp = await client.post(
        f"/api/v1/projects/alert-sim-pct/alert-destinations/"
        f"{destination_id}/rules/{rule_id}/simulate?days=7"
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert len(payload["firings"]) == 1
    rendered_item = payload["firings"][0]["rendered_item"]
    assert "actual=8%" in rendered_item
    assert "expected=4%" in rendered_item
    assert "delta=4% (100.0%)" in rendered_item


@pytest.mark.asyncio
async def test_alert_rule_simulate_includes_project_global_metric_anomaly(
    client: AsyncClient,
) -> None:
    """Regression: catalog metric anomalies are project-global,
    stored with scope_type='metric' and a NULL scan_config_id. The simulator's
    old scan_config inner join silently dropped them, so metric-including rules
    never fired. The simulator must now load them (scoped via MetricDefinition)
    and resolve their scope_name to the metric's display name — while non-metric
    (event) loading stays byte-identical.
    """
    from tripl.models.metric_anomaly import MetricAnomaly
    from tripl.models.metric_definition import MetricDefinition

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Sim Global", "slug": "alert-sim-global"},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    destination_resp = await client.post(
        "/api/v1/projects/alert-sim-global/alert-destinations",
        json={
            "type": "slack",
            "name": "Sim Global Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/simglobal",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/alert-sim-global/alert-destinations/{destination_id}/rules",
        json={
            "name": "Metric + Event Rule",
            "enabled": True,
            "include_project_total": True,
            "include_event_types": True,
            "include_events": True,
            "include_metrics": True,
            "notify_on_spike": True,
            "notify_on_drop": True,
            "min_percent_delta": 0,
            "min_absolute_delta": 0,
            "min_expected_count": 0,
            "cooldown_minutes": 60,
            "filters": [],
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    now = datetime.now(UTC)
    metric_id = uuid.uuid4()
    event_scope_ref = str(uuid.uuid4())
    async with TestSessionLocal() as session, session.begin():
        data_source = DataSource(
            id=uuid.uuid4(),
            name="ds-global",
            db_type="clickhouse",
            host="h",
            port=8123,
            database_name="d",
            username="u",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        scan = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="sc-global",
            base_query="SELECT 1",
            cardinality_threshold=100,
            interval="1h",
        )
        metric = MetricDefinition(
            id=metric_id,
            project_id=project_id,
            name="signups",
            display_name="Signups",
            kind="sql",
            config={},
            data_source_id=data_source.id,
            interval="1h",
            status="active",
            unit=None,
        )
        session.add_all([scan, metric])
        await session.flush()
        # Project-global catalog metric anomaly: NULL scan_config_id. The old
        # simulator inner-joined scan_configs and silently dropped these rows.
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=None,
                scope_type="metric",
                scope_ref=str(metric_id),
                event_id=None,
                event_type_id=None,
                bucket=now - timedelta(days=1),
                actual_count=200.0,
                expected_count=20.0,
                stddev=1.0,
                z_score=10.0,
                direction="spike",
            )
        )
        # Non-metric (event) anomaly stays anchored to a scan config and must
        # still load exactly as before (unchanged behavior).
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=scan.id,
                scope_type="event",
                scope_ref=event_scope_ref,
                event_id=None,
                event_type_id=None,
                bucket=now - timedelta(days=1, minutes=5),
                actual_count=150.0,
                expected_count=15.0,
                stddev=1.0,
                z_score=9.0,
                direction="spike",
            )
        )

    resp = await client.post(
        f"/api/v1/projects/alert-sim-global/alert-destinations/"
        f"{destination_id}/rules/{rule_id}/simulate?days=7"
    )
    assert resp.status_code == 200
    payload = resp.json()

    # Both the project-global metric anomaly and the event anomaly are loaded.
    assert payload["anomalies_considered"] == 2
    assert payload["matched_before_cooldown"] == 2

    firings_by_scope = {f["scope_type"]: f for f in payload["firings"]}
    # Regression: the event anomaly still fires (non-metric loading unchanged),
    # and the previously-dropped project-global metric anomaly now fires too.
    assert set(firings_by_scope) == {"metric", "event"}

    # Core defect fix: the metric anomaly's scope_name resolves to the metric's
    # display name, not the raw UUID scope_ref.
    metric_firing = firings_by_scope["metric"]
    assert metric_firing["scope_ref"] == str(metric_id)
    assert metric_firing["scope_name"] == "Signups"
    assert metric_firing["scope_name"] != metric_firing["scope_ref"]


def test_simulate_rule_firings_respects_cooldown_override() -> None:
    from tripl.alerting_matching import simulate_rule_firings

    rule = _build_rule(cooldown_minutes=60)
    scope = str(uuid.uuid4())
    base = datetime(2026, 5, 1, 12, tzinfo=UTC)
    # One scan for all three: the cooldown partition includes the scan,
    # and three separate scans would be three separate clocks.
    scan = uuid.uuid4()
    anomalies = [
        _build_anomaly(base, scope_ref=scope, scan_config_id=scan),
        _build_anomaly(base.replace(hour=12, minute=15), scope_ref=scope, scan_config_id=scan),
        _build_anomaly(base.replace(hour=12, minute=30), scope_ref=scope, scan_config_id=scan),
    ]

    # Without override: saved cooldown=60 → only the first fires.
    assert len(simulate_rule_firings(rule, anomalies)) == 1

    # Override to 0: every anomaly fires.
    assert len(simulate_rule_firings(rule, anomalies, cooldown_minutes_override=0)) == 3

    # Override to 10: 15-min and 30-min anomalies each clear the gate.
    assert len(simulate_rule_firings(rule, anomalies, cooldown_minutes_override=10)) == 3

    # Override to 20: only first and third clear (second is 15 min after first).
    fired_20 = simulate_rule_firings(rule, anomalies, cooldown_minutes_override=20)
    assert [a.bucket for a in fired_20] == [anomalies[0].bucket, anomalies[2].bucket]


async def _seed_simulate_fixture(
    client: AsyncClient,
    slug: str,
) -> dict[str, object]:
    """A project with one destination, one wide-open rule and three scopes.

    The three scopes deliberately disagree on every knob the replay can override,
    so one seeding is enough for all of them:

    ==========  ========  ========  =======  =======
    scope       expected    actual  percent  z-score
    ==========  ========  ========  =======  =======
    loud            20.0     200.0     900%     10.0
    quiet          100.0     150.0      50%      4.2
    thin             5.0      20.0     300%      8.0
    ==========  ========  ========  =======  =======

    The project keeps the ``ProjectAnomalySettings`` row it was created with, so
    every replay driven from this fixture quotes ``DEFAULT_SIGMA_THRESHOLD`` as
    its saved sigma. Sigma is a PROJECT setting and the replay reads it
    from there alone; the ``ScanConfig.sigma_threshold`` column
    is a per-scan copy nothing scores against and no API writes. That is why the
    ``second_scan_sigma`` knob this fixture used to carry is gone: a second scan
    disagreeing on that column could not move the quoted number, so it had
    nothing left to control. Telling the two columns apart needs values that are
    the default on neither side, and those cases live in test_alerting_service_regressions.py.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": f"Sim {slug}", "slug": slug},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    destination_resp = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "slack",
            "name": "Sim Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/sim",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations/{destination_id}/rules",
        json={
            "name": "Sim Rule",
            "enabled": True,
            "include_project_total": True,
            "include_event_types": True,
            "include_events": True,
            "notify_on_spike": True,
            "notify_on_drop": True,
            # Wide open, so every gate below is the override's doing and not the
            # rule's.
            "min_percent_delta": 0,
            "min_absolute_delta": 0,
            "min_expected_count": 0,
            "cooldown_minutes": 60,
            "filters": [],
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    now = datetime.now(UTC)
    scopes = {
        "loud": (20.0, 200.0, 10.0),
        "quiet": (100.0, 150.0, 4.2),
        "thin": (5.0, 20.0, 8.0),
    }
    scope_refs = {name: str(uuid.uuid4()) for name in scopes}
    async with TestSessionLocal() as session, session.begin():
        data_source = DataSource(
            id=uuid.uuid4(),
            name="ds",
            db_type="clickhouse",
            host="h",
            port=8123,
            database_name="d",
            username="u",
            password_encrypted="",
        )
        session.add(data_source)
        await session.flush()
        scan = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="sc",
            base_query="SELECT 1",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add(scan)
        await session.flush()
        from tripl.models.metric_anomaly import MetricAnomaly

        for name, (expected, actual, z_score) in scopes.items():
            session.add(
                MetricAnomaly(
                    id=uuid.uuid4(),
                    scan_config_id=scan.id,
                    scope_type="event",
                    scope_ref=scope_refs[name],
                    event_id=None,
                    event_type_id=None,
                    bucket=now - timedelta(days=1),
                    actual_count=actual,
                    expected_count=expected,
                    stddev=1.0,
                    z_score=z_score,
                    direction="spike",
                )
            )
        scan_id = scan.id

    return {
        "project_id": project_id,
        "destination_id": destination_id,
        "rule_id": rule_id,
        "scan_id": scan_id,
        "scope_refs": scope_refs,
    }


def _simulate_url(fixture: dict[str, object], slug: str) -> str:
    return (
        f"/api/v1/projects/{slug}/alert-destinations/"
        f"{fixture['destination_id']}/rules/{fixture['rule_id']}/simulate"
    )


@pytest.mark.asyncio
async def test_simulate_tries_a_percent_threshold_without_saving_it_on_a_live_rule(
    client: AsyncClient,
) -> None:
    """Part 3: replay accepted only ``days`` and a cooldown, so
    asking "would min % 300 cut these" meant editing a rule that is live-routing
    to a real channel and waiting to see what production did."""
    slug = "sim-pct-override"
    fixture = await _seed_simulate_fixture(client, slug)
    url = _simulate_url(fixture, slug)

    baseline = (await client.post(f"{url}?days=7")).json()
    assert len(baseline["firings"]) == 3
    assert baseline["min_percent_delta_used"] == 0.0
    assert baseline["min_percent_delta_saved"] == 0.0

    # 300 drops `quiet` (50%) and keeps `thin` — which is exactly 300%, and the
    # live gate is ``< threshold``, so the boundary belongs to the alert.
    tightened = (await client.post(f"{url}?days=7&min_percent_delta_override=300")).json()
    assert {firing["scope_ref"] for firing in tightened["firings"]} == {
        fixture["scope_refs"]["loud"],  # type: ignore[index]
        fixture["scope_refs"]["thin"],  # type: ignore[index]
    }
    assert tightened["matched_before_cooldown"] == 2
    # The candidates are all still THERE — a rule threshold does not un-detect
    # anything, it only declines to deliver it.
    assert tightened["anomalies_considered"] == 3
    assert tightened["min_percent_delta_used"] == 300.0
    assert tightened["min_percent_delta_saved"] == 0.0

    # The whole point: nothing was written. The rule still routes exactly as it
    # did before the question was asked.
    rule = (
        await client.get(f"/api/v1/projects/{slug}/alert-destinations/{fixture['destination_id']}")
    ).json()["rules"][0]
    assert rule["min_percent_delta"] == 0.0
    assert len((await client.post(f"{url}?days=7")).json()["firings"]) == 3


@pytest.mark.asyncio
async def test_simulate_tries_a_min_expected_count_without_saving_it(client: AsyncClient) -> None:
    slug = "sim-count-override"
    fixture = await _seed_simulate_fixture(client, slug)
    url = _simulate_url(fixture, slug)

    tightened = (await client.post(f"{url}?days=7&min_expected_count_override=50")).json()
    # Only `quiet` expects 100; `loud` (20) and `thin` (5) are below the floor.
    assert [firing["scope_ref"] for firing in tightened["firings"]] == [
        fixture["scope_refs"]["quiet"]  # type: ignore[index]
    ]
    assert tightened["min_expected_count_used"] == 50.0
    assert tightened["min_expected_count_saved"] == 0.0
    assert tightened["anomalies_considered"] == 3

    rule = (
        await client.get(f"/api/v1/projects/{slug}/alert-destinations/{fixture['destination_id']}")
    ).json()["rules"][0]
    assert rule["min_expected_count"] == 0.0


@pytest.mark.asyncio
async def test_simulate_sigma_override_re_reads_what_the_detector_recorded(
    client: AsyncClient,
) -> None:
    """A sigma what-if is about DETECTION, so it removes candidates outright.

    The rule thresholds decline to deliver a signal that exists; a stricter sigma
    says the signal was never recorded, which has to show in
    ``anomalies_considered`` as well or the two numbers would describe different
    worlds.
    """
    slug = "sim-sigma-override"
    fixture = await _seed_simulate_fixture(client, slug)
    url = _simulate_url(fixture, slug)

    baseline = (await client.post(f"{url}?days=7")).json()
    assert baseline["anomalies_considered"] == 3
    # No override: `used` mirrors the SAVED threshold, and saved is the
    # PROJECT's Detection setting, never the scan's column.
    # This fixture keeps the row the project was created with, so both numbers
    # are ``DEFAULT_SIGMA_THRESHOLD``,
    # and this test cannot tell the two sources apart, because the scan column's
    # own default happens to be the same number. The ones that can are in
    # test_alerting_service_regressions.py, which seeds a project sigma and a scan column that
    # agree with neither each other nor the default.
    assert baseline["sigma_threshold_saved"] == DEFAULT_SIGMA_THRESHOLD
    assert baseline["sigma_threshold_used"] == DEFAULT_SIGMA_THRESHOLD

    strict = (await client.post(f"{url}?days=7&sigma_threshold_override=5")).json()
    # `quiet` was scored at z=4.2 and would not have been written at all.
    assert strict["anomalies_considered"] == 2
    assert strict["matched_before_cooldown"] == 2
    assert {firing["scope_ref"] for firing in strict["firings"]} == {
        fixture["scope_refs"]["loud"],  # type: ignore[index]
        fixture["scope_refs"]["thin"],  # type: ignore[index]
    }
    assert strict["sigma_threshold_used"] == 5.0
    assert strict["sigma_threshold_saved"] == 4.0

    # Exactly at a candidate's z-score still keeps it: the detector's own test is
    # ``|z| >= threshold``, and the replay must not disagree with it.
    boundary = (await client.post(f"{url}?days=7&sigma_threshold_override=8")).json()
    assert {firing["scope_ref"] for firing in boundary["firings"]} == {
        fixture["scope_refs"]["loud"],  # type: ignore[index]
        fixture["scope_refs"]["thin"],  # type: ignore[index]
    }

    # Lowering it cannot conjure anything: the rows below the scan's threshold
    # were never written, so there is nothing on disk to bring back.
    loosened = (await client.post(f"{url}?days=7&sigma_threshold_override=1")).json()
    assert loosened["anomalies_considered"] == 3
    assert loosened["sigma_threshold_used"] == 1.0


@pytest.mark.asyncio
async def test_simulate_rejects_overrides_that_cannot_mean_anything(client: AsyncClient) -> None:
    slug = "sim-bad-override"
    fixture = await _seed_simulate_fixture(client, slug)
    url = _simulate_url(fixture, slug)

    for query in (
        "min_percent_delta_override=-1",
        "min_expected_count_override=-1",
        # Zero sigma is not "no filter": the detector divides by the spread, so
        # nothing is ever scored against it.
        "sigma_threshold_override=0",
        # Above the ceiling the false-positive ratchet itself respects.
        "sigma_threshold_override=10.5",
    ):
        resp = await client.post(f"{url}?days=7&{query}")
        assert resp.status_code == 422, query
