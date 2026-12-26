"""One resolver names every ``(scope_type, scope_ref)`` pair, whoever asks."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricScopeType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.user import User
from tripl.schemas.event_metric import SignalTriageScope
from tripl.services.alerting.alert_owner_notify_service import notify_signal_owners
from tripl.services.signals.annotation_scope_names import PROJECT_TOTAL_NAME, resolve_scope_names
from tripl.tests.conftest import TestSessionLocal


async def _seed(client: AsyncClient, slug: str) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """A project with one named object per scope type, by scope type."""

    async def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = await client.post(path, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    project_id = uuid.UUID((await post("/api/v1/projects", {"name": slug, "slug": slug}))["id"])
    base = f"/api/v1/projects/{slug}"
    event_type = await post(f"{base}/event-types", {"name": "track", "display_name": "Track"})
    event = await post(f"{base}/events", {"event_type_id": event_type["id"], "name": "Purchase"})
    async with TestSessionLocal() as session:
        source = DataSource(
            name=f"wh-{slug}",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="",
        )
        session.add(source)
        await session.flush()
        scan = ScanConfig(
            project_id=project_id,
            data_source_id=source.id,
            name="Web events",
            base_query="SELECT 1",
        )
        metric = MetricDefinition(
            project_id=project_id, name="orders", display_name="Orders", kind="fact", config={}
        )
        session.add_all([scan, metric])
        await session.commit()
        return project_id, {
            "event": uuid.UUID(event["id"]),
            "event_type": uuid.UUID(event_type["id"]),
            "metric": metric.id,
            "project_total": scan.id,
        }


@pytest.mark.asyncio
async def test_every_scope_type_resolves_only_inside_its_project(client: AsyncClient) -> None:
    project_id, ids = await _seed(client, "scope-names")
    _other_id, foreign = await _seed(client, "scope-names-other")
    mine = [(kind, str(object_id)) for kind, object_id in ids.items()]
    # The ref is text: a spelling the database would not have written still names
    # the same object, under the key the caller asked with.
    respelled = [(kind, ref.upper()) for kind, ref in mine]
    unknown = [
        *((kind, str(object_id)) for kind, object_id in foreign.items()),
        *((kind, str(uuid.uuid4())) for kind in ids),
        *((kind, "not-a-uuid") for kind in ids),
        ("schema_drift", str(ids["event"])),
        (None, str(ids["event"])),
        ("event", None),
    ]
    labels = {
        "event": "Purchase",
        "event_type": "Track",
        "metric": "Orders",
        "project_total": "Web events",
    }

    async with TestSessionLocal() as session:
        by_scan = await resolve_scope_names(session, project_id, [*mine, *respelled, *unknown])
        by_label = await resolve_scope_names(
            session,
            project_id,
            [*mine, *respelled, *unknown],
            project_total_label=PROJECT_TOTAL_NAME,
        )

    assert by_scan == {scope: labels[scope[0]] for scope in [*mine, *respelled]}
    # A signal on a project total is named even when its scan is gone.
    assert {ref for kind, ref in by_label if kind == "project_total"} == {
        ref for kind, ref in [*mine, *respelled, *unknown] if kind == "project_total"
    }
    assert {name for (kind, _), name in by_label.items() if kind == "project_total"} == {
        PROJECT_TOTAL_NAME
    }
    assert {k: v for k, v in by_label.items() if k[0] != "project_total"} == {
        k: v for k, v in by_scan.items() if k[0] != "project_total"
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("event", "Purchase"),
        ("event_type", "Track"),
        ("metric", "Orders"),
        ("project_total", PROJECT_TOTAL_NAME),
    ],
)
async def test_the_owner_email_names_the_signal_by_its_scope(
    client: AsyncClient, kind: str, expected: str
) -> None:
    slug = f"owner-scope-{kind.replace('_', '-')}"
    _project_id, ids = await _seed(client, slug)
    signal = SignalTriageScope(
        scan_config_id=None if kind == "metric" else ids["project_total"],
        scope_type=MetricScopeType(kind),
        scope_ref=str(ids[kind]),
        bucket=datetime(2026, 9, 27, 9, tzinfo=UTC),
    )
    async with TestSessionLocal() as session:
        session.add(
            MetricAnomaly(
                scan_config_id=signal.scan_config_id,
                scope_type=kind,
                scope_ref=signal.scope_ref,
                event_id=ids["event"] if kind == "event" else None,
                event_type_id=ids["event_type"] if kind == "event_type" else None,
                bucket=signal.bucket,
                actual_count=3,
                expected_count=12,
                stddev=1,
                z_score=-9,
                direction="drop",
            )
        )
        await session.flush()
        actor = User(id=uuid.uuid4(), email="editor@example.com", name="Editor")

        result = await notify_signal_owners(session, slug, signal, actor)

    assert result.target_name == expected
