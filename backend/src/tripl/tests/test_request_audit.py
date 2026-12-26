"""The router's audit recorder: what it fills in, and which rows carry no name."""

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Request
from httpx import AsyncClient
from pydantic import BaseModel

from tripl.api.audit import Audit
from tripl.services.audit import audit_service

_ROUTERS = Path(__file__).resolve().parents[1] / "api" / "v1"

# Rows whose target has no name of its own, or that stand for many targets.
_NAMELESS = {
    "anomaly_settings.dry_run",
    "anomaly_settings.update",
    "chart_annotation.delete",
    "event.bulk_create",
    "event.bulk_delete",
    "event.bulk_update",
    "event.duplicate_dismiss",
    "event_comment.action",
    "event_comment.create",
    "event_comment.delete",
    "event_photo.comment_create",
    "event_photo.comment_delete",
    "event_photo.delete",
    "event_photo.figma_attach",
    "event_photo.reorder",
    "event_photo.upload",
    "event_type.add_owner",
    "event_type.remove_owner",
    "fact_table.preview",
    "metric.fact_preview",
    "metric.preview",
    "metric.series_preview",
    "metric_definition.bulk_update",
    "plan.csv_import",
    "plan_branch.add_reviewer",
    "plan_branch.comment_create",
    "plan_branch.comment_delete",
    "plan_branch.remove_reviewer",
    "plan_branch.resolution_batch_save",
    "plan_branch.resolution_delete",
    "plan_branch.resolution_save",
    "relation.create",
    "relation.delete",
    "relation.update",
    "settings.update",
    "variable.bulk_delete",
    "variable.bulk_update",
}


def test_every_router_row_names_its_target_unless_listed() -> None:
    nameless: set[str] = set()
    seen = 0
    for path in sorted(_ROUTERS.glob("*.py")):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "audit"
            ):
                continue
            seen += 1
            if len(call.args) == 1 and "target_name" not in {kw.arg for kw in call.keywords}:
                nameless.add(ast.unparse(call.args[0]).strip("'"))
    assert seen > 100
    assert nameless == _NAMELESS


class _Body(BaseModel):
    name: str
    note: str | None = None


_ID = uuid.UUID(int=7)


@pytest.mark.parametrize(
    ("args", "kwargs", "expected"),
    [
        (
            ("variable.create", SimpleNamespace(id=_ID, name="plan")),
            {"payload": _Body(name="plan")},
            {
                "target_type": "variable",
                "target_id": _ID,
                "target_name": "plan",
                "payload": {"name": "plan", "note": None},
                "project_slug": "shop",
            },
        ),
        (
            ("field.delete",),
            {"target_type": "field_definition", "target_id": _ID, "target_name": "sku"},
            {
                "target_type": "field_definition",
                "target_id": _ID,
                "target_name": "sku",
                "payload": None,
                "project_slug": "shop",
            },
        ),
        (
            ("scan_config.event_groups.apply",),
            {"target_id": _ID, "project_slug": "other", "commit": False},
            {
                "target_type": "scan_config",
                "target_id": _ID,
                "target_name": "",
                "project_slug": "other",
                "commit": False,
            },
        ),
        (
            ("settings.update",),
            {"payload": {"changed": ["ai"]}, "organization_id": None},
            {"target_type": "settings", "target_id": None, "organization_id": None},
        ),
    ],
)
async def test_the_recorder_fills_in_the_request(
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    rows: list[dict[str, Any]] = []

    async def _record(session: Any, **row: Any) -> None:
        rows.append({"session": session, **row})

    monkeypatch.setattr(audit_service, "record", _record)
    session: Any = object()
    user: Any = object()
    request = Request({"type": "http", "path_params": {"slug": "shop"}})

    await Audit(request, session, user)(*args, **kwargs)

    (row,) = rows
    assert row["session"] is session and row["user"] is user
    assert row["action"] == args[0]
    assert {key: row[key] for key in expected} == expected


@pytest.mark.parametrize("noun", ["event", "metric", "variable"])
@pytest.mark.parametrize("size", [0, 200, 201])
def test_a_bulk_payload_counts_everything_and_samples_the_lists(noun: str, size: int) -> None:
    ids = [uuid.UUID(int=n) for n in range(size)]
    names = [f"n{n}" for n in range(size)]
    # A request field may not shadow a fixed key.
    extra = {"status": "live", "count": -1, f"{noun}_ids": ["x"], "truncated": None}

    payload = audit_service.bulk_payload(noun, ids, names=names, extra=extra)

    assert payload == {
        "status": "live",
        "count": size,
        f"{noun}_ids": [str(target_id) for target_id in ids[:200]],
        f"{noun}_names": names[:200],
        "truncated": size > 200,
    }
    assert f"{noun}_names" not in audit_service.bulk_payload(noun, ids)


async def _post(client: AsyncClient, url: str, body: dict[str, Any] | None = None) -> dict:
    resp = await client.post(f"/api/v1{url}", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _names(client: AsyncClient, slug: str) -> dict[str, tuple[str, str]]:
    """The project's rows: ``{action: (target_id, target_name)}``."""
    resp = await client.get(f"/api/v1/projects/{slug}/audit?limit=200")
    assert resp.status_code == 200, resp.text
    return {row["action"]: (row["target_id"], row["target_name"]) for row in resp.json()["items"]}


async def _scan(client: AsyncClient, slug: str, name: str) -> str:
    source = await _post(
        client,
        "/data-sources",
        {
            "name": f"{slug}-{name}",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "analytics",
        },
    )
    scan = await _post(
        client,
        f"/projects/{slug}/scans",
        {
            "data_source_id": source["id"],
            "name": name,
            "base_query": "SELECT * FROM events",
            "time_column": "created_at",
            "interval": "1h",
            "event_group_rules": [
                {"name": "group", "conditions": [{"field": "event_name", "pattern": "^x"}]}
            ],
        },
    )
    return str(scan["id"])


@pytest.mark.parametrize(
    ("path", "body", "action"),
    [
        ("run", None, "scan_config.run"),
        (
            "metrics/replay",
            {"time_from": "2026-04-01T00:00:00Z", "time_to": "2026-04-02T00:00:00Z"},
            "scan_config.metrics_replay",
        ),
        ("event-groups/apply", None, "scan_config.event_groups.apply"),
    ],
)
async def test_every_scan_job_a_person_starts_names_the_scan(
    client: AsyncClient, path: str, body: dict[str, Any] | None, action: str
) -> None:
    await _post(client, "/projects", {"name": "Jobs", "slug": "scan-job-names"})
    scan_id = await _scan(client, "scan-job-names", "hourly")

    await _post(client, f"/projects/scan-job-names/scans/{scan_id}/{path}", body)

    assert (await _names(client, "scan-job-names"))[action] == (scan_id, "hourly")


async def test_every_delete_row_names_what_was_deleted(client: AsyncClient) -> None:
    slug = "delete-names"
    base = f"/projects/{slug}"
    await _post(client, "/projects", {"name": "Deletes", "slug": slug})
    event_type = await _post(client, f"{base}/event-types", {"name": "pv", "display_name": "PV"})
    fields = f"{base}/event-types/{event_type['id']}/fields"
    field = await _post(
        client, fields, {"name": "sku", "display_name": "SKU", "field_type": "string"}
    )
    meta = await _post(
        client, f"{base}/meta-fields", {"name": "jira", "display_name": "J", "field_type": "string"}
    )
    scan_id = await _scan(client, slug, "nightly")
    deletes = [
        ("field.delete", f"{fields}/{field['id']}", field["id"], "sku"),
        ("meta_field.delete", f"{base}/meta-fields/{meta['id']}", meta["id"], "jira"),
        ("event_type.delete", f"{base}/event-types/{event_type['id']}", event_type["id"], "pv"),
        ("scan_config.delete", f"{base}/scans/{scan_id}", scan_id, "nightly"),
    ]
    for _, url, _, _ in deletes:
        resp = await client.delete(f"/api/v1{url}")
        assert resp.status_code == 204, resp.text

    rows = await _names(client, slug)

    assert {action: rows[action] for action, *_ in deletes} == {
        action: (target_id, name) for action, _, target_id, name in deletes
    }
