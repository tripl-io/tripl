"""An alert rule narrowed to one scan: what it matches, and what deleting the scan does."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.scan_config import ScanConfig
from tripl.tests._alert_world import _build_anomaly, _build_rule
from tripl.tests.conftest import TestSessionLocal


async def _seed_scan_config(project_id: uuid.UUID, name: str) -> uuid.UUID:
    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name=f"{name} DS",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name=name,
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add_all([data_source, scan_config])
        await session.commit()
        return scan_config.id


@pytest.mark.asyncio
async def test_alert_rule_can_be_narrowed_to_one_scan(client: AsyncClient) -> None:
    """The HTTP surface round-trips ``scan_config_id`` and validates it.

    NULL means "every scan in the project" — today's behaviour and the default,
    so an existing rule keeps working untouched.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Scan Bound", "slug": "scan-bound", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    other_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Other Project", "slug": "scan-bound-other", "description": ""},
    )
    assert other_resp.status_code == 201
    foreign_scan_id = await _seed_scan_config(uuid.UUID(other_resp.json()["id"]), "Foreign Scan")

    scan_id = await _seed_scan_config(project_id, "Old events (iOS)")

    destination_resp = await client.post(
        "/api/v1/projects/scan-bound/alert-destinations",
        json={
            "type": "slack",
            "name": "Main Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    # Default: unbound, i.e. the whole project.
    default_resp = await client.post(
        f"/api/v1/projects/scan-bound/alert-destinations/{destination_id}/rules",
        json={"name": "Project rule"},
    )
    assert default_resp.status_code == 201
    assert default_resp.json()["scan_config_id"] is None

    created_resp = await client.post(
        f"/api/v1/projects/scan-bound/alert-destinations/{destination_id}/rules",
        json={"name": "iOS only", "scan_config_id": str(scan_id)},
    )
    assert created_resp.status_code == 201
    rule = created_resp.json()
    assert rule["scan_config_id"] == str(scan_id)

    # A scan from another project is not addressable from here.
    foreign_resp = await client.post(
        f"/api/v1/projects/scan-bound/alert-destinations/{destination_id}/rules",
        json={"name": "Cross project", "scan_config_id": str(foreign_scan_id)},
    )
    assert foreign_resp.status_code == 404

    foreign_patch = await client.patch(
        f"/api/v1/projects/scan-bound/alert-destinations/{destination_id}/rules/{rule['id']}",
        json={"scan_config_id": str(foreign_scan_id)},
    )
    assert foreign_patch.status_code == 404

    # An explicit null widens the rule back to the project.
    widened = await client.patch(
        f"/api/v1/projects/scan-bound/alert-destinations/{destination_id}/rules/{rule['id']}",
        json={"scan_config_id": None},
    )
    assert widened.status_code == 200
    assert widened.json()["scan_config_id"] is None


@pytest.mark.asyncio
async def test_deleting_a_scan_disables_the_rules_bound_to_it(client: AsyncClient) -> None:
    """A deleted scan must neither destroy nor silently widen its rules.

    CASCADE would take the rule's name, thresholds, templates and filters with
    it (and its delivery history through ``AlertDelivery.rule_id``). A bare SET
    NULL would re-point a rule that was deliberately narrowed to the noisiest
    scan at the whole project, so deleting that scan would START paging on every
    other one. The rule is therefore kept, unbound AND disabled: visible in the
    UI, inert until someone re-aims it.
    """
    from tripl.services.scans.scan_service import delete_scan_config

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Scan Delete", "slug": "scan-delete", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_id = await _seed_scan_config(project_id, "Doomed Scan")

    destination_resp = await client.post(
        "/api/v1/projects/scan-delete/alert-destinations",
        json={
            "type": "slack",
            "name": "Main Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    bound_resp = await client.post(
        f"/api/v1/projects/scan-delete/alert-destinations/{destination_id}/rules",
        json={"name": "Bound rule", "scan_config_id": str(scan_id)},
    )
    assert bound_resp.status_code == 201
    bound_rule_id = uuid.UUID(bound_resp.json()["id"])

    untouched_resp = await client.post(
        f"/api/v1/projects/scan-delete/alert-destinations/{destination_id}/rules",
        json={"name": "Project rule"},
    )
    assert untouched_resp.status_code == 201
    untouched_rule_id = uuid.UUID(untouched_resp.json()["id"])

    async with TestSessionLocal() as session:
        await delete_scan_config(session, "scan-delete", scan_id)

    async with TestSessionLocal() as session:
        bound = await session.get(AlertRule, bound_rule_id)
        assert bound is not None, "deleting a scan must not delete its alert rule"
        assert bound.scan_config_id is None
        assert bound.enabled is False, "an orphaned rule must not widen to the project"

        untouched = await session.get(AlertRule, untouched_rule_id)
        assert untouched is not None
        assert untouched.enabled is True


@pytest.mark.asyncio
async def test_deleting_a_data_source_disables_the_rules_bound_to_its_scans(
    client: AsyncClient,
) -> None:
    """The other way a scan config dies, and the one that skipped the unbind.

    ``DataSource.scan_configs`` is delete-orphan, so removing a source takes its
    scans with it WITHOUT going through ``delete_scan_config``. The FK is ON
    DELETE SET NULL and NULL means "the whole project", so a rule narrowed to the
    noisiest scan would come back re-aimed at every other scan the moment its
    source was removed — paging on exactly what the operator was silencing.
    """
    from tripl.services.scans.datasource_service import delete_data_source

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "DS Delete", "slug": "ds-delete", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_id = await _seed_scan_config(project_id, "Doomed Scan")

    async with TestSessionLocal() as session:
        seeded = await session.get(ScanConfig, scan_id)
        assert seeded is not None
        data_source_id = seeded.data_source_id

    destination_resp = await client.post(
        "/api/v1/projects/ds-delete/alert-destinations",
        json={
            "type": "slack",
            "name": "Main Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    bound_resp = await client.post(
        f"/api/v1/projects/ds-delete/alert-destinations/{destination_id}/rules",
        json={"name": "Bound rule", "scan_config_id": str(scan_id)},
    )
    assert bound_resp.status_code == 201
    bound_rule_id = uuid.UUID(bound_resp.json()["id"])

    async with TestSessionLocal() as session:
        await delete_data_source(session, data_source_id)

    async with TestSessionLocal() as session:
        assert await session.get(ScanConfig, scan_id) is None, "the cascade did not run"
        bound = await session.get(AlertRule, bound_rule_id)
        assert bound is not None, "deleting a data source must not delete its alert rule"
        assert bound.enabled is False, "an orphaned rule must not widen to the project"


def test_a_scan_bound_rule_ignores_every_other_scan() -> None:
    """A rule narrowed to one scan must not fire on a sibling scan's anomaly.

    Rules hang off a destination, destinations off a project, and dispatch runs
    once per scan config — so before ``AlertRule.scan_config_id`` existed, one
    rule fired for every scan in the project and there was no filter field able
    to say otherwise (``AlertRuleFilterField`` is event_type/event/direction and
    ``filter_matches_anomaly`` passes anything else through).
    """
    from tripl.alerting_matching import rule_matches_anomaly

    watched_scan = uuid.uuid4()
    other_scan = uuid.uuid4()
    bucket = datetime(2026, 5, 1, 12, tzinfo=UTC)
    rule = _build_rule(scan_config_id=watched_scan)

    mine = _build_anomaly(bucket, scan_config_id=watched_scan)
    theirs = _build_anomaly(bucket, scan_config_id=other_scan)

    assert rule_matches_anomaly(rule, mine) is True
    assert rule_matches_anomaly(rule, theirs) is False

    # NULL is the migration's no-op: an unbound rule keeps watching the project.
    project_rule = _build_rule()
    assert rule_matches_anomaly(project_rule, mine) is True
    assert rule_matches_anomaly(project_rule, theirs) is True


def test_a_scan_bound_rule_has_nothing_to_say_about_catalog_metrics() -> None:
    """``include_metrics`` goes inert once a rule is bound to a scan.

    Catalog metric anomalies are project-global — their row carries a NULL
    ``scan_config_id`` — so "this scan only" and "this project-wide series"
    cannot both be true. The scan gate wins; only an unbound rule delivers them.
    """
    from tripl.alerting_matching import rule_matches_anomaly

    metric_anomaly = _build_anomaly(
        datetime(2026, 5, 1, 12, tzinfo=UTC),
        scope_type="metric",
        scan_config_id=None,
    )

    bound = _build_rule(include_metrics=True, scan_config_id=uuid.uuid4())
    assert rule_matches_anomaly(bound, metric_anomaly) is False

    unbound = _build_rule(include_metrics=True)
    assert rule_matches_anomaly(unbound, metric_anomaly) is True


def test_a_scan_bound_rule_ignores_another_scans_drift() -> None:
    """The gate has to reach the dataclass candidates too, not only anomaly rows.

    Schema / distribution / variable-value drift and release regressions arrive
    as ``DriftAlertCandidate`` dataclasses rather than ORM rows. If they did not
    carry the scan they came from, a scan-bound rule would silently keep firing
    on every scan's drift.
    """
    from tripl.alerting_matching import DriftAlertCandidate, rule_matches_anomaly

    watched_scan = uuid.uuid4()

    def _drift(scan_config_id: uuid.UUID) -> DriftAlertCandidate:
        return DriftAlertCandidate(
            id=uuid.uuid4(),
            scan_config_id=scan_config_id,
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

    rule = _build_rule(include_schema_drifts=True, scan_config_id=watched_scan)
    assert rule_matches_anomaly(rule, _drift(watched_scan)) is True
    assert rule_matches_anomaly(rule, _drift(uuid.uuid4())) is False


@pytest.mark.asyncio
async def test_monitor_detail_names_the_scan_a_rule_is_narrowed_to(client: AsyncClient) -> None:
    """A scan-bound monitor says WHICH scan, on every response that builds it.

    The detail screen never named the binding, while the docs told the reader to
    go and check that scan's own distribution-drift list before trusting
    ``scope_readiness`` — a project verdict that a sibling scan can satisfy on a
    bound rule's behalf. Naming the scan does not fix that verdict; it makes the
    documented workaround reachable.

    ``scope_readiness`` is asserted UNCHANGED here on purpose: it is still the
    project's answer, and re-pointing it at the named scan on this response only
    would give one field name two meanings across two responses.
    """
    from tripl.services.scans.scan_service import delete_scan_config

    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Monitor Scan", "slug": "monitor-scan", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_id = await _seed_scan_config(project_id, "Legacy iOS scan")
    # A SIBLING scan that does watch a column. This is the shape the issue
    # describes: the bound scan feeds distribution drift nothing, the project
    # reads ready because this one does, and the reader is left to work out
    # which scan to look at.
    sibling_id = await _seed_scan_config(project_id, "Web scan")
    async with TestSessionLocal() as session:
        sibling = await session.get(ScanConfig, sibling_id)
        assert sibling is not None
        sibling.distribution_drift_fields = ["country"]
        await session.commit()

    destination_resp = await client.post(
        "/api/v1/projects/monitor-scan/alert-destinations",
        json={
            "type": "slack",
            "name": "Mon Slack",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/scan",
        },
    )
    assert destination_resp.status_code == 201
    destination_id = destination_resp.json()["id"]

    rule_resp = await client.post(
        f"/api/v1/projects/monitor-scan/alert-destinations/{destination_id}/rules",
        json={
            "name": "iOS only",
            "scan_config_id": str(scan_id),
            "include_distribution_drifts": True,
            "filters": [],
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    detail = (await client.get(f"/api/v1/projects/monitor-scan/monitors/{rule_id}")).json()
    assert detail["scan_config_id"] == str(scan_id)
    assert detail["scan_name"] == "Legacy iOS scan"
    # The binding is named BESIDE the readiness block, never folded into it. The
    # verdict is still True — the SIBLING scan watches a column, this rule's own
    # scan does not — which is the shipped limitation this task mitigates rather
    # than fixes. It reads identically on the monitors list, which is what stops
    # one field name meaning two things on two responses.
    assert detail["scope_readiness"]["distribution_drift"] is True
    summary = (await client.get("/api/v1/projects/monitor-scan/monitors-summary")).json()
    assert detail["scope_readiness"] == summary["scope_readiness"]

    # Mute and unmute return the same model through the same builder.
    muted_until = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    mute_resp = await client.post(
        f"/api/v1/projects/monitor-scan/monitors/{rule_id}/mute",
        json={"muted_until": muted_until},
    )
    assert mute_resp.status_code == 200
    assert mute_resp.json()["scan_config_id"] == str(scan_id)
    assert mute_resp.json()["scan_name"] == "Legacy iOS scan"

    unmute_resp = await client.post(f"/api/v1/projects/monitor-scan/monitors/{rule_id}/unmute")
    assert unmute_resp.status_code == 200
    assert unmute_resp.json()["scan_name"] == "Legacy iOS scan"

    # Deleting the scan unbinds AND disables the rule
    # (``disable_rules_bound_to_scan``), so the monitor must come back nameless
    # and off rather than 404 — the row the OUTER join exists for, produced by
    # the path that actually creates it in production.
    async with TestSessionLocal() as session:
        await delete_scan_config(session, "monitor-scan", scan_id)

    orphaned = await client.get(f"/api/v1/projects/monitor-scan/monitors/{rule_id}")
    assert orphaned.status_code == 200
    assert orphaned.json()["scan_config_id"] is None
    assert orphaned.json()["scan_name"] is None
    assert orphaned.json()["rule_enabled"] is False
