"""Rows scoped to an event type go with it when the type is deleted."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_rule import AlertRule
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.chart_annotation import ChartAnnotation
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.release_regression import ReleaseRegression
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_event_delete_references import (
    _BUCKET,
    _branch,
    _create_destination,
    _create_rule,
    _delete_event_type,
    _filter_rows,
    _Fixture,
    _seed_project,
)


def _scoped_rows(fx: _Fixture, type_id: uuid.UUID) -> list[Any]:
    """One row per table that names an event type by ``scope_type``/``scope_ref``."""
    ref = str(type_id)
    detection: dict[str, Any] = {
        "scan_config_id": fx.scan_config_id,
        "scope_type": "event_type",
        "scope_ref": ref,
        "event_type_id": type_id,
        "bucket": _BUCKET,
        "actual_count": 100.0,
        "expected_count": 10.0,
    }
    score: dict[str, Any] = {
        "stddev": 1.0,
        "z_score": 9.0,
        "effective_stddev": 1.0,
        "detector_kind": "phase",
        "direction": "spike",
    }
    return [
        MetricAnomaly(**detection, **score),
        MetricBreakdownAnomaly(
            **detection,
            **score,
            breakdown_column="country",
            breakdown_value="DE",
            is_other=False,
            kind="volume",
        ),
        ReleaseRegression(
            scan_config_id=fx.scan_config_id,
            scope_type="event_type",
            scope_ref=ref,
            event_type_id=type_id,
            app_version_column="app_version",
            version="2.0",
            previous_version="1.0",
            kind="volume_drop",
            observed_count=10,
            expected_count=100.0,
            ratio=0.1,
            share_prev=0.5,
            share_new=0.05,
            release_share=0.3,
            window_from=_BUCKET,
            window_to=_BUCKET,
        ),
        MetricBaseline(
            scan_config_id=fx.scan_config_id,
            scope_type="event_type",
            scope_ref=ref,
            bucket=_BUCKET,
            expected_count=10.0,
            effective_stddev=1.0,
        ),
        AnomalyScopeOverride(
            project_id=fx.project_id,
            scan_config_id=fx.scan_config_id,
            scope_type="event_type",
            scope_ref=ref,
            scope_name="a type",
            sigma_threshold=4.5,
            min_expected_count=15,
            false_positive_count=1,
        ),
        ChartAnnotation(
            project_id=fx.project_id,
            scope_type="event_type",
            scope_ref=ref,
            bucket=_BUCKET,
            label="deploy",
        ),
    ]


_SCOPED_MODELS = (
    MetricAnomaly,
    MetricBreakdownAnomaly,
    ReleaseRegression,
    MetricBaseline,
    AnomalyScopeOverride,
    ChartAnnotation,
)


async def test_deleting_a_type_removes_every_row_scoped_to_it(client: AsyncClient) -> None:
    fx = await _seed_project(client, "type-delete-rows")
    async with TestSessionLocal() as session:
        session.add_all(_scoped_rows(fx, fx.doomed_event_type_id))
        session.add_all(_scoped_rows(fx, fx.survivor_event_type_id))
        await session.commit()

    await _delete_event_type(client, fx)

    async with TestSessionLocal() as session:
        for model in _SCOPED_MODELS:
            refs = (await session.execute(select(model.scope_ref))).scalars().all()
            assert list(refs) == [str(fx.survivor_event_type_id)], model.__name__


@pytest.mark.parametrize("door", ["branch delete", "revert", "merge"])
async def test_every_branch_door_that_drops_a_type_clears_its_rows(
    client: AsyncClient, door: str
) -> None:
    fx = await _seed_project(client, f"type-door-{door.replace(' ', '-')}")
    base = f"/api/v1/projects/{fx.slug}"
    branch_id = await _branch(client, fx.slug, "work")
    branch = f"{base}/branches/{branch_id}"
    if door == "merge":
        doomed = fx.doomed_event_type_id
        types = (await client.get(f"{base}/event-types?branch={branch_id}")).json()
        copy_id = next(item["id"] for item in types if item["name"] == "checkout")
        dropped = await client.delete(f"{base}/event-types/{copy_id}?branch={branch_id}")
        assert dropped.status_code == 204, dropped.text
    else:
        added = await client.post(
            f"{base}/event-types?branch={branch_id}",
            json={"name": "extra", "display_name": "Extra"},
        )
        assert added.status_code == 201, added.text
        doomed = uuid.UUID(added.json()["id"])
    async with TestSessionLocal() as session:
        session.add_all(_scoped_rows(fx, doomed))
        session.add_all(_scoped_rows(fx, fx.survivor_event_type_id))
        await session.commit()

    if door == "branch delete":
        resp = await client.delete(branch)
    elif door == "revert":
        resp = await client.post(
            f"{branch}/revert", json={"entity_type": "event_type", "name": "extra"}
        )
    else:
        for action in ("submit", "approve"):
            moved = await client.post(f"{branch}/transition", json={"action": action})
            assert moved.status_code == 200, moved.text
        resp = await client.post(f"{branch}/merge")
    assert resp.is_success, resp.text

    async with TestSessionLocal() as session:
        for model in _SCOPED_MODELS:
            refs = (await session.execute(select(model.scope_ref))).scalars().all()
            assert list(refs) == [str(fx.survivor_event_type_id)], model.__name__


@pytest.mark.parametrize(
    ("operator", "keeps_another"),
    [
        ("eq", False),
        ("ne", False),
        ("in", False),
        ("not_in", False),
        ("in", True),
        ("not_in", True),
    ],
)
async def test_deleting_a_type_rewrites_the_filters_naming_it(
    client: AsyncClient, operator: str, keeps_another: bool
) -> None:
    fx = await _seed_project(
        client, f"type-filter-{operator}-{int(keeps_another)}".replace("_", "-")
    )
    doomed = str(fx.doomed_event_type_id)
    survivor = str(fx.survivor_event_type_id)
    rule_id = await _create_rule(
        client,
        fx.slug,
        await _create_destination(client, fx.slug),
        name="typed",
        filters=[
            {
                "field": "event_type",
                "operator": operator,
                "values": [doomed, survivor] if keeps_another else [doomed],
            }
        ],
    )

    await _delete_event_type(client, fx)

    expected = [("event_type", operator, [survivor])] if keeps_another else []
    assert await _filter_rows(rule_id) == expected
    async with TestSessionLocal() as session:
        rule = await session.get(AlertRule, rule_id)
        assert rule is not None
        # Only an emptied inclusive filter would widen the rule, so only it
        # switches the rule off.
        assert rule.enabled is (keeps_another or operator in ("ne", "not_in"))
