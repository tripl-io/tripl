"""Release scorecard over stored data: two scans, drift timing, code checks, gaps."""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.check_run import CheckRun, CheckRunCall
from tripl.models.domain_enums import SchemaDriftType
from tripl.models.event import Event
from tripl.models.property_drift import PropertyDrift
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SchemaDrift
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.tests._plan_branches import _seed_plan
from tripl.tests._project_ids import project_id_by_slug
from tripl.tests._release_scorecard import (
    GO_LIVE_HOUR,
    HOURS,
    T0,
    _main_variable,
    scorecard,
    seed_branch,
    seed_event_counts,
    seed_events,
    seed_scan,
)
from tripl.tests.conftest import TestSessionLocal


async def seed_check_run(
    slug: str, calls: list[tuple[uuid.UUID, str, int, str]], *, current: bool = True
) -> None:
    project_id = await project_id_by_slug(slug)
    async with TestSessionLocal() as session:
        run = CheckRun(
            project_id=project_id,
            repository="org/app",
            check_root=".",
            commit_sha="abc",
            ref="main",
            is_default_branch=True,
            is_current=current,
            calls_total=len(calls),
            calls_ok=0,
            calls_warning=0,
            calls_error=0,
            calls_dynamic=0,
        )
        session.add(run)
        await session.flush()
        for event_id, path, line, status in calls:
            session.add(
                CheckRunCall(run_id=run.id, event_id=event_id, path=path, line=line, status=status)
            )
        await session.commit()


def _by_name(card: Any) -> dict[str, Any]:
    return {e.name: e for e in card.events}


@pytest.mark.asyncio
async def test_two_scans_give_one_verdict_per_scan(client: AsyncClient) -> None:
    slug = "rsc-two"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["arrives", "silent", "late"])
    ios = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    # Android spells the version differently and has only just started rolling out.
    android = await seed_scan(
        slug, "android", versions={"6.20.0": (0, HOURS, 1000), "6.21": (HOURS - 3, HOURS, 10)}
    )
    for scan in (ios, android):
        await seed_event_counts(scan, ids["arrives"], {"6.21.0": 5, "6.21": 5})
    await seed_event_counts(ios, ids["late"], {"6.22.0": 4})
    await seed_branch(
        client, slug, "ship", target="6.21", scope=[ids["arrives"], ids["silent"], ids["late"]]
    )

    card = await scorecard(slug, "6.21.0")

    assert card.status == "live"
    assert card.live_since == T0 + timedelta(hours=GO_LIVE_HOUR)
    by_scan = {s.scan_name: s for s in card.scans}
    assert by_scan["ios"].status == "live"
    assert by_scan["android"].status == "rolling_out"
    assert by_scan["android"].matched_versions == ["6.21"]
    events = _by_name(card)
    cells = {
        name: {c.scan_config_id: c for c in events[name].cells}
        for name in ("arrives", "silent", "late")
    }
    assert cells["arrives"][ios].verdict == "arrived"
    assert cells["arrives"][android].verdict == "arrived"
    assert cells["silent"][ios].verdict == "missing"
    assert cells["silent"][android].verdict == "too_early"
    assert cells["late"][ios].verdict == "arrived_late"
    assert cells["late"][ios].first_version == "6.22.0"
    assert events["silent"].verdict == "missing"
    assert card.totals.missing == 1
    assert card.totals.arrived_late == 1
    assert card.totals.arrived == 1
    assert card.totals.events == 3


@pytest.mark.asyncio
async def test_missing_event_shows_where_the_code_sends_it(client: AsyncClient) -> None:
    slug = "rsc-code"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["silent", "other"])
    await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["silent"], ids["other"]])
    await seed_check_run(
        slug,
        [
            (ids["silent"], "src/a.ts", 12, "ok"),
            (ids["silent"], "src/b.ts", 7, "ok"),
        ],
    )
    await seed_check_run(slug, [(ids["silent"], "old/stale.ts", 1, "ok")], current=False)

    events = _by_name(await scorecard(slug, "6.21.0"))

    assert [(c.path, c.line) for c in events["silent"].in_code] == [
        ("src/a.ts", 12),
        ("src/b.ts", 7),
    ]
    assert events["other"].verdict == "missing"
    assert events["other"].in_code == []


@pytest.mark.asyncio
async def test_open_drift_shows_even_when_it_predates_go_live(client: AsyncClient) -> None:
    """Drift timestamps are refreshed on each detection, so age says nothing about the release."""
    slug = "rsc-drift"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["arrives", "quiet"])
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    await seed_event_counts(scan, ids["arrives"], {"6.21.0": 5})
    await seed_event_counts(scan, ids["quiet"], {"6.21.0": 5})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=list(ids.values()))
    project_id, variable_id = await _main_variable(slug)
    old = T0 + timedelta(hours=GO_LIVE_HOUR - 5)
    async with TestSessionLocal() as session:
        session.add_all(
            [
                PropertyDrift(
                    project_id=project_id,
                    variable_id=variable_id,
                    event_id=ids["arrives"],
                    scan_config_id=scan,
                    kind="missing_required",
                    status="open",
                    detected_at=old,
                ),
                VariableValueDrift(
                    project_id=project_id,
                    variable_id=variable_id,
                    event_id=ids["arrives"],
                    scan_config_id=scan,
                    observed_values=["x"],
                    status="open",
                    detected_at=old,
                ),
                PropertyDrift(
                    project_id=project_id,
                    variable_id=variable_id,
                    event_id=ids["quiet"],
                    scan_config_id=scan,
                    kind="missing_required",
                    status="accepted",
                    detected_at=old,
                ),
            ]
        )
        await session.commit()

    card = await scorecard(slug, "6.21.0")
    events = _by_name(card)

    assert sorted(s.kind for s in events["arrives"].contract) == ["property_drift", "value_drift"]
    assert events["quiet"].contract == []
    assert card.totals.breaks_contract == 1


@pytest.mark.asyncio
async def test_schema_drift_is_a_type_wide_note(client: AsyncClient) -> None:
    slug = "rsc-schema"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["arrives"])
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    await seed_event_counts(scan, ids["arrives"], {"6.21.0": 5})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["arrives"]])
    async with TestSessionLocal() as session:
        type_id = await session.scalar(
            select(Event.event_type_id).where(Event.id == ids["arrives"])
        )
        assert type_id is not None
        session.add(
            SchemaDrift(
                event_type_id=type_id,
                scan_config_id=scan,
                field_name="after",
                drift_type=SchemaDriftType.type_changed.value,
                status="open",
                detected_at=T0 + timedelta(hours=GO_LIVE_HOUR - 5),
            )
        )
        await session.commit()

    card = await scorecard(slug, "6.21.0")
    contract = _by_name(card)["arrives"].contract

    assert [s.kind for s in contract] == ["schema_drift"]
    assert "after" in contract[0].summary
    assert "all events of this type" in contract[0].summary


@pytest.mark.asyncio
async def test_platform_specific_events_are_not_missing_on_the_other_scan(
    client: AsyncClient,
) -> None:
    slug = "rsc-types"
    await _seed_plan(client, slug)
    types = {
        t["name"]: t["id"]
        for t in (await client.get(f"/api/v1/projects/{slug}/event-types")).json()
    }
    screen = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "screen", "display_name": "Screen"}
    )
    assert screen.status_code == 201
    track_id, screen_id = uuid.UUID(types["track"]), uuid.UUID(screen.json()["id"])
    created = await client.post(
        f"/api/v1/projects/{slug}/events", json={"event_type_id": str(screen_id), "name": "home"}
    )
    assert created.status_code == 201
    ids = await seed_events(client, slug, ["pay"])
    ids["home"] = uuid.UUID(created.json()["id"])
    versions = {"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    mobile = await seed_scan(slug, "mobile", versions=versions, carried_type_id=track_id)
    web = await seed_scan(slug, "web", versions=versions, carried_type_id=screen_id)
    await seed_event_counts(mobile, ids["pay"], {"6.21.0": 5})
    await seed_event_counts(web, ids["home"], {"6.21.0": 5})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["pay"], ids["home"]])

    card = await scorecard(slug, "6.21.0")

    assert {e.name: e.verdict for e in card.events} == {"pay": "arrived", "home": "arrived"}
    assert card.totals.missing == 0
    by_scan = {c.scan_config_id: c.verdict for c in _by_name(card)["home"].cells}
    assert by_scan == {mobile: "not_in_scan", web: "arrived"}


@pytest.mark.asyncio
async def test_event_of_a_type_no_scan_stores_is_still_judged(client: AsyncClient) -> None:
    slug = "rsc-notype"
    await _seed_plan(client, slug)
    screen = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "screen", "display_name": "Screen"}
    )
    created = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": screen.json()["id"], "name": "home"},
    )
    ids = await seed_events(client, slug, ["pay"])
    await seed_scan(
        slug,
        "mobile",
        versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)},
    )
    await seed_branch(
        client, slug, "ship", target="6.21.0", scope=[ids["pay"], uuid.UUID(created.json()["id"])]
    )

    assert _by_name(await scorecard(slug, "6.21.0"))["home"].verdict == "missing"


@pytest.mark.asyncio
async def test_dev_build_traffic_does_not_make_an_event_arrive(client: AsyncClient) -> None:
    slug = "rsc-debug"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["pay"])
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    async with TestSessionLocal() as session:
        config = await session.get(ScanConfig, scan)
        assert config is not None
        config.app_version_prerelease_pattern = r"\+debug"
        await session.commit()
    await seed_event_counts(scan, ids["pay"], {"6.21.0+debug": 5})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["pay"]])

    assert _by_name(await scorecard(slug, "6.21.0"))["pay"].verdict == "missing"


@pytest.mark.asyncio
async def test_failing_calls_count_only_from_the_current_check_run(client: AsyncClient) -> None:
    slug = "rsc-check"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["arrives"])
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    await seed_event_counts(scan, ids["arrives"], {"6.21.0": 5})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["arrives"]])
    await seed_check_run(slug, [(ids["arrives"], "old.ts", 3, "error")], current=False)
    assert _by_name(await scorecard(slug, "6.21.0"))["arrives"].contract == []

    await seed_check_run(slug, [(ids["arrives"], "src/x.ts", 9, "error")])

    contract = _by_name(await scorecard(slug, "6.21.0"))["arrives"].contract
    assert [(s.kind, s.summary) for s in contract] == [
        ("check_error", "Code check error at src/x.ts:9")
    ]


@pytest.mark.asyncio
async def test_contract_signals_wait_for_go_live(client: AsyncClient) -> None:
    slug = "rsc-notlive"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["arrives"])
    await seed_scan(slug, "ios", versions={"6.20.0": (0, HOURS, 1000)})
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["arrives"]])
    await seed_check_run(slug, [(ids["arrives"], "src/x.ts", 9, "error")])

    card = await scorecard(slug, "6.21.0")

    assert card.status == "not_seen"
    assert [c.verdict for c in card.events[0].cells] == ["too_early"]
    assert card.events[0].contract == []
    assert [w.code for w in card.warnings] == ["never_seen"]
    assert "6.20.0" in card.warnings[0].message


@pytest.mark.asyncio
async def test_deleted_event_has_no_verdict(client: AsyncClient) -> None:
    slug = "rsc-deleted"
    await _seed_plan(client, slug)
    await seed_scan(slug, "ios", versions={"6.20.0": (0, HOURS, 1000)})
    ghost = uuid.uuid4()
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ghost])

    card = await scorecard(slug, "6.21.0")

    [event] = card.events
    assert event.deleted is True
    assert event.cells == []
    assert card.totals.events == 1
    assert card.totals.missing == 0


@pytest.mark.asyncio
async def test_branch_without_a_saved_event_list_says_unknown(client: AsyncClient) -> None:
    slug = "rsc-null"
    await _seed_plan(client, slug)
    await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0": (GO_LIVE_HOUR, HOURS, 500)}
    )
    branch_id = await seed_branch(client, slug, "old", target="6.21.0", scope=None)

    card = await scorecard(slug, "6.21.0")

    assert card.status == "live"
    assert card.events == []
    assert [b.scope_known for b in card.branches] == [False]
    assert [b.id for b in card.branches] == [branch_id]
    assert "scope_unknown" in [w.code for w in card.warnings]


@pytest.mark.asyncio
async def test_project_without_a_version_column_has_no_scans(client: AsyncClient) -> None:
    slug = "rsc-nocol"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["a"])
    await seed_scan(slug, "plain", versions={}, column=None)
    await seed_branch(client, slug, "ship", target="6.21.0", scope=[ids["a"]])

    card = await scorecard(slug, "6.21.0")

    assert card.scans == []
    assert [e.verdict for e in card.events] == ["unknown"]
    assert "no_version_scan" in [w.code for w in card.warnings]


@pytest.mark.asyncio
async def test_single_scan_with_a_platform_column_says_platforms_are_combined(
    client: AsyncClient,
) -> None:
    slug = "rsc-platform"
    await _seed_plan(client, slug)
    await seed_scan(slug, "one", versions={"6.20.0": (0, HOURS, 1000)}, platform_column="os")

    card = await scorecard(slug, "6.20.0")

    [warning] = [w for w in card.warnings if w.code == "platform_combined"]
    assert "os" in warning.message


@pytest.mark.asyncio
async def test_prerelease_target_shows_arrivals_and_never_missing(client: AsyncClient) -> None:
    slug = "rsc-pre"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["arrives", "silent"])
    scan = await seed_scan(
        slug, "ios", versions={"6.20.0": (0, HOURS, 1000), "6.21.0-beta.1": (0, HOURS, 900)}
    )
    await seed_event_counts(scan, ids["arrives"], {"6.21.0-beta.1": 5})
    await seed_branch(
        client, slug, "ship", target="6.21.0-beta.1", scope=[ids["arrives"], ids["silent"]]
    )

    card = await scorecard(slug, "6.21.0-beta.1")

    assert card.status == "prerelease"
    events = _by_name(card)
    assert events["arrives"].verdict == "arrived"
    assert events["silent"].verdict == "too_early"


@pytest.mark.asyncio
async def test_closed_branches_are_left_out(client: AsyncClient) -> None:
    slug = "rsc-closed"
    await _seed_plan(client, slug)
    ids = await seed_events(client, slug, ["a"])
    await seed_scan(slug, "ios", versions={"6.20.0": (0, HOURS, 1000)})
    await seed_branch(client, slug, "shelved", target="6.21.0", scope=[ids["a"]], status="closed")

    card = await scorecard(slug, "6.21.0")

    assert card.branches == []
    assert card.events == []
    assert "no_branch" in [w.code for w in card.warnings]
