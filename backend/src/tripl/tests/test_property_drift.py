"""Property drift (F23.5) and the per-event required threshold (F23.4.5)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.core.analyzers._event_generator_variables import ContextFacts
from tripl.core.property_drift import (
    DEFAULT_REQUIRED_PRESENCE,
    _type_change_detail,
    event_findings,
    type_findings,
)
from tripl.core.property_schema import type_admits
from tripl.models.property_drift import PropertyDrift, PropertyDriftKind
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.tests.conftest import TestSessionLocal

V1, V2, V3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
E1, E2 = uuid.uuid4(), uuid.uuid4()


def _presence(rate: float) -> ContextFacts:
    return ContextFacts(
        source_column="", value_kind="high", observed_count=0, values=[], presence_rate=rate
    )


def test_a_new_key_is_reported_only_against_a_described_event() -> None:
    findings = event_findings(
        presence={(V1, E1): 1.0, (V2, E1): 0.3, (V2, E2): 0.5},
        measured_events={E1, E2},
        entries={E1: {V1: False}},
        thresholds={},
        json_variables=set(),
    )
    assert [(f.variable_id, f.event_id, f.kind) for f in findings] == [
        (V2, E1, PropertyDriftKind.new_property)
    ]
    assert findings[0].detail == {"presence_rate": 0.3}


def test_a_required_key_below_the_threshold_or_absent_is_missing() -> None:
    findings = event_findings(
        presence={(V1, E1): 0.97, (V2, E1): 0.5},
        measured_events={E1},
        entries={E1: {V1: True, V2: True, V3: True}},
        thresholds={E1: None},
        json_variables={V1, V2, V3},
    )
    missing = {f.variable_id: f.detail for f in findings}
    assert missing == {
        V2: {"presence_rate": 0.5, "threshold": DEFAULT_REQUIRED_PRESENCE},
        V3: {"presence_rate": 0.0, "threshold": DEFAULT_REQUIRED_PRESENCE},
    }


def test_the_threshold_is_the_events_own() -> None:
    findings = event_findings(
        presence={(V1, E1): 0.5},
        measured_events={E1},
        entries={E1: {V1: True}},
        thresholds={E1: 0.4},
        json_variables={V1},
    )
    assert findings == []


def test_a_required_property_no_json_column_carries_is_not_judged() -> None:
    findings = event_findings(
        presence={},
        measured_events={E1},
        entries={E1: {V1: True}},
        thresholds={},
        json_variables=set(),
    )
    assert findings == []


@pytest.mark.parametrize(
    ("expected", "observed", "admitted"),
    [
        ("string", "string", True),
        ("string", "datetime", True),
        ("string", "number", False),
        ("datetime", "date", True),
        ("date", "datetime", False),
        ("json", "string_array", True),
        ("number", "string", False),
    ],
)
def test_type_admits(expected: str, observed: str, admitted: bool) -> None:
    assert type_admits(expected, observed) is admitted


def test_type_change_skips_placeholder_scan_variables() -> None:
    from tripl.core.analyzers._event_generator_variables import SCAN_PROVENANCE_DESCRIPTION

    placeholder = Variable(
        id=V1,
        name="a",
        source_name="payload.a",
        variable_type="string",
        description=SCAN_PROVENANCE_DESCRIPTION,
        bindings=["payload.a"],
        excluded_from_scans=False,
    )
    typed = Variable(
        id=V2,
        name="b",
        source_name="payload.b",
        variable_type="number",
        description=SCAN_PROVENANCE_DESCRIPTION,
        bindings=["payload.b"],
        excluded_from_scans=False,
    )
    findings = type_findings(
        [placeholder, typed],
        {"payload.a": ("number", None), "payload.b": ("string", None)},
    )
    assert [(f.variable_id, f.detail["observed_type"]) for f in findings] == [(V2, "string")]


# --- API ---------------------------------------------------------------------

EVENT = "purchase:success"


async def _seed(client: AsyncClient, slug: str) -> tuple[str, str, str]:
    await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "track", "display_name": "Track"}
    )
    field = await client.post(
        f"/api/v1/projects/{slug}/event-types/{et.json()['id']}/fields",
        json={"name": "payload", "display_name": "Payload", "field_type": "json"},
    )
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et.json()["id"], "name": EVENT},
    )
    variable = await client.post(
        f"/api/v1/projects/{slug}/properties",
        json={"name": "amount", "variable_type": "number", "bindings": ["payload.amount"]},
    )
    assert variable.status_code == 201, variable.text
    return variable.json()["id"], event.json()["id"], field.json()["id"]


async def _drift(var_id: str, event_id: str | None, kind: str, detail: dict) -> str:
    async with TestSessionLocal() as session, session.begin():
        variable = await session.get(Variable, uuid.UUID(var_id))
        assert variable is not None
        drift = PropertyDrift(
            project_id=variable.project_id,
            variable_id=variable.id,
            event_id=uuid.UUID(event_id) if event_id else None,
            kind=kind,
            detail=detail,
        )
        session.add(drift)
    return str(drift.id)


async def _act(client: AsyncClient, slug: str, drift_id: str, body: dict):
    return await client.post(
        f"/api/v1/projects/{slug}/properties/property-drifts/{drift_id}/action", json=body
    )


@pytest.mark.asyncio
async def test_accepting_a_new_property_puts_it_on_the_list(client: AsyncClient) -> None:
    slug = "pdrift-new"
    var_id, event_id, _ = await _seed(client, slug)
    drift_id = await _drift(var_id, event_id, "new_property", {"presence_rate": 0.3})

    listed = await client.get(
        f"/api/v1/projects/{slug}/properties/property-drifts?active_only=true"
    )
    assert listed.status_code == 200, listed.text
    [item] = listed.json()["items"]
    assert (item["kind"], item["variable_name"], item["event_name"]) == (
        "new_property",
        "amount",
        EVENT,
    )

    resp = await _act(client, slug, drift_id, {"action": "accept"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "accepted"
    props = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}/properties")).json()
    assert [(p["name"], p["required"], p["values"]) for p in props] == [("amount", False, None)]
    after = await client.get(f"/api/v1/projects/{slug}/properties/property-drifts?active_only=true")
    assert after.json()["total"] == 0


@pytest.mark.asyncio
async def test_accepting_a_missing_required_property_makes_it_optional(
    client: AsyncClient,
) -> None:
    slug = "pdrift-missing"
    var_id, event_id, _ = await _seed(client, slug)
    await client.put(
        f"/api/v1/projects/{slug}/properties/{var_id}/event-overrides/{event_id}",
        json={"required": True},
    )
    drift_id = await _drift(
        var_id, event_id, "missing_required", {"presence_rate": 0.5, "threshold": 0.95}
    )
    resp = await _act(client, slug, drift_id, {"action": "accept", "note": "optional by design"})
    assert resp.status_code == 200, resp.text
    [prop] = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}/properties")).json()
    assert prop["required"] is False


@pytest.mark.asyncio
async def test_accepting_a_type_change_retypes_the_variable(client: AsyncClient) -> None:
    slug = "pdrift-type"
    var_id, _, _ = await _seed(client, slug)
    drift_id = await _drift(
        var_id,
        None,
        "type_change",
        {"expected_type": "number", "observed_type": "string", "observed_schema": None},
    )
    resp = await _act(client, slug, drift_id, {"action": "accept"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["event_id"] is None
    items = (await client.get(f"/api/v1/projects/{slug}/properties")).json()["items"]
    assert items[0]["variable_type"] == "string"


async def _type_drift(var_id: str, observed_types: list[str]) -> str:
    latest = observed_types[-1]
    schema: dict = {"type": "string"}
    if latest == "date":
        schema["format"] = "date"
    elif latest == "number":
        schema = {"type": "number"}
    return await _drift(
        var_id,
        None,
        "type_change",
        {
            "expected_type": "number",
            "observed_type": latest,
            "observed_types": observed_types,
            "observed_schema": schema,
        },
    )


@pytest.mark.asyncio
async def test_a_mixed_type_history_cannot_be_accepted(client: AsyncClient) -> None:
    slug = "pdrift-mixed"
    var_id, _, _ = await _seed(client, slug)
    drift_id = await _type_drift(var_id, ["string", "boolean"])

    resp = await _act(client, slug, drift_id, {"action": "accept"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == (
        "The warehouse sends this property as more than one type (string, boolean), so no"
        " single type can be accepted. Dismiss it as a false positive or exclude the"
        " property from scans."
    )
    [variable] = (await client.get(f"/api/v1/projects/{slug}/properties")).json()["items"]
    assert variable["variable_type"] == "number"
    [drift] = (await client.get(f"/api/v1/projects/{slug}/properties/property-drifts")).json()[
        "items"
    ]
    assert drift["status"] == "open"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("observed_types", "written", "schema"),
    [
        (["string", "date"], "string", {"type": "string"}),
        (["datetime", "date"], "datetime", {"type": "string", "format": "date-time"}),
        (["string_array", "number_array"], "json", None),
    ],
)
async def test_accepting_writes_the_type_that_admits_the_whole_history(
    client: AsyncClient, observed_types: list[str], written: str, schema: dict | None
) -> None:
    slug = f"pdrift-admits-{written}"
    var_id, _, _ = await _seed(client, slug)
    drift_id = await _type_drift(var_id, observed_types)

    resp = await _act(client, slug, drift_id, {"action": "accept"})
    assert resp.status_code == 200, resp.text
    [variable] = (await client.get(f"/api/v1/projects/{slug}/properties")).json()["items"]
    assert (variable["variable_type"], variable["json_schema"]) == (written, schema)


@pytest.mark.asyncio
async def test_snooze_needs_a_future_instant(client: AsyncClient) -> None:
    slug = "pdrift-snooze"
    var_id, event_id, _ = await _seed(client, slug)
    drift_id = await _drift(var_id, event_id, "new_property", {"presence_rate": 0.3})
    assert (await _act(client, slug, drift_id, {"action": "snooze"})).status_code == 422
    until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    snoozed = await _act(client, slug, drift_id, {"action": "snooze", "snoozed_until": until})
    assert snoozed.json()["status"] == "snoozed"
    reopened = await _act(client, slug, drift_id, {"action": "reopen"})
    assert reopened.json()["status"] == "open"


@pytest.mark.asyncio
async def test_suggested_required_follows_the_events_threshold(client: AsyncClient) -> None:
    slug = "pdrift-suggest"
    var_id, event_id, field_id = await _seed(client, slug)
    await client.put(
        f"/api/v1/projects/{slug}/properties/{var_id}/event-overrides/{event_id}", json={}
    )
    [prop] = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}/properties")).json()
    assert prop["suggested_required"] is None

    async with TestSessionLocal() as session, session.begin():
        variable = await session.get(Variable, uuid.UUID(var_id))
        assert variable is not None
        session.add(
            VariableValue(
                project_id=variable.project_id,
                branch_id=variable.branch_id,
                variable_id=variable.id,
                event_id=uuid.UUID(event_id),
                field_definition_id=uuid.UUID(field_id),
                source_column="payload.amount",
                value_kind="high",
                observed_count=1,
                values=["10"],
                presence_rate=0.9,
            )
        )
    [prop] = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}/properties")).json()
    assert prop["suggested_required"] is False

    patched = await client.patch(
        f"/api/v1/projects/{slug}/events/{event_id}", json={"required_presence_threshold": 0.85}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["required_presence_threshold"] == 0.85
    [prop] = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}/properties")).json()
    assert prop["suggested_required"] is True

    refused = await client.patch(
        f"/api/v1/projects/{slug}/events/{event_id}", json={"required_presence_threshold": 1.5}
    )
    assert refused.status_code == 422


@pytest.mark.asyncio
async def test_the_threshold_travels_with_a_branch(client: AsyncClient) -> None:
    slug = "pdrift-branch"
    _, event_id, _ = await _seed(client, slug)
    branch = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": "feature"})
    branch_id = branch.json()["id"]
    events = (await client.get(f"/api/v1/projects/{slug}/events?branch={branch_id}")).json()
    b_event = events["items"][0]["id"]
    await client.patch(
        f"/api/v1/projects/{slug}/events/{b_event}?branch={branch_id}",
        json={"required_presence_threshold": 0.7},
    )
    diff = (await client.get(f"/api/v1/projects/{slug}/branches/{branch_id}/diff")).json()
    assert "required_presence_threshold" in str(diff)
    for action in ("submit", "approve"):
        await client.post(
            f"/api/v1/projects/{slug}/branches/{branch_id}/transition", json={"action": action}
        )
    merged = await client.post(f"/api/v1/projects/{slug}/branches/{branch_id}/merge")
    assert merged.status_code == 200, merged.text
    on_main = (await client.get(f"/api/v1/projects/{slug}/events/{event_id}")).json()
    assert on_main["required_presence_threshold"] == 0.7


def test_an_accepted_finding_reopens_when_it_recurs() -> None:
    """Accepting changes the plan so the finding cannot recur; if it does, it is new."""
    from tripl.core.property_drift import Finding, upsert_findings
    from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED

    class _Session:
        def __init__(self, rows: list[PropertyDrift]) -> None:
            self.rows = rows

        def execute(self, _query: object):
            rows = self.rows

            class _Result:
                def scalars(self):
                    return iter(rows)

            return _Result()

        def add(self, row: PropertyDrift) -> None:
            self.rows.append(row)

    project_id = uuid.uuid4()
    accepted = PropertyDrift(
        project_id=project_id,
        variable_id=V1,
        event_id=E1,
        kind="new_property",
        status=SCHEMA_DRIFT_STATUS_ACCEPTED,
        detail={},
    )
    session = _Session([accepted])
    upsert_findings(
        session,  # type: ignore[arg-type]
        project_id=project_id,
        scan_config_id=None,
        findings=[Finding(V1, E1, PropertyDriftKind.new_property, {"presence_rate": 0.2})],
    )
    assert accepted.status == "open"
    assert accepted.detail == {"presence_rate": 0.2}


# --- A type change across scans ------------------------------------------------
#
# Each scan judges a small sample, so a type that disagrees in one sample may
# agree in the next. The finding stays one row across such scans, counting
# them, and clears only once no scan has disagreed for the grace period.

T0 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def seats(sync_session) -> Variable:
    from tripl.models.project import Project

    project = Project(id=uuid.uuid4(), name="Drift", slug="drift", description="")
    sync_session.add(project)
    sync_session.flush()
    variable = Variable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="seats",
        source_name="payload.seats",
        variable_type="number",
        description="Seats on the plan",
        bindings=["payload.seats"],
        excluded_from_scans=False,
    )
    sync_session.add(variable)
    sync_session.commit()
    return variable


def _scan(db, variable: Variable, observed: str | None, at: datetime) -> None:
    """One scan of ``payload.seats``; ``observed`` None is a scan that inferred nothing."""
    from tripl.core.property_drift import settle_type_findings

    types = {} if observed is None else {"payload.seats": (observed, None)}
    settle_type_findings(
        db,
        project_id=variable.project_id,
        scan_config_id=None,
        findings=type_findings([variable], types),
        checked={variable.id} if types else set(),
        now=at,
    )
    db.commit()
    # Read back what the database holds, naive timestamps and all.
    db.expire_all()


def _rows(db, variable: Variable) -> list[PropertyDrift]:
    from sqlalchemy import select

    return list(
        db.execute(select(PropertyDrift).where(PropertyDrift.variable_id == variable.id)).scalars()
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def test_type_change_flapping_keeps_one_row(sync_session, seats: Variable) -> None:
    ids: set[uuid.UUID] = set()
    last_disagreed = None
    for hour, observed in enumerate(["string", "number", "string", "number", "number", "string"]):
        at = T0 + timedelta(hours=hour)
        _scan(sync_session, seats, observed, at)
        if observed == "string":
            last_disagreed = at
        [row] = _rows(sync_session, seats)
        ids.add(row.id)
        assert _aware(row.detected_at) == last_disagreed
    assert len(ids) == 1
    assert row.detail["scans_checked"] == 6
    assert row.detail["scans_disagreed"] == 3
    assert row.detail["observed_types"] == ["string"]
    assert row.detail["last_disagreed"] == last_disagreed.isoformat()


def test_type_change_clears_after_quiet_grace(sync_session, seats: Variable) -> None:
    _scan(sync_session, seats, "string", T0)
    _scan(sync_session, seats, "number", T0 + timedelta(days=1))
    [row] = _rows(sync_session, seats)
    assert row.detail["scans_checked"] == 2
    _scan(sync_session, seats, "number", T0 + timedelta(days=8))
    assert _rows(sync_session, seats) == []


def _plan(db, seats: Variable) -> Variable:
    """A second number property of the same project, bound to ``payload.plan``."""
    variable = Variable(
        id=uuid.uuid4(),
        project_id=seats.project_id,
        name="plan",
        source_name="payload.plan",
        variable_type="number",
        description="Plan tier",
        bindings=["payload.plan"],
        excluded_from_scans=False,
    )
    db.add(variable)
    db.commit()
    return variable


def test_unchecked_scan_changes_nothing(sync_session, seats: Variable) -> None:
    from tripl.core.property_drift import settle_type_findings

    plan = _plan(sync_session, seats)
    _scan(sync_session, seats, "string", T0)
    _scan(sync_session, plan, "string", T0)
    [before] = _rows(sync_session, seats)
    detail, detected_at = dict(before.detail), before.detected_at
    # A scan that checked only ``plan``, and agreed, eight days on: past the
    # grace, so it clears ``plan``'s row; ``seats`` it did not check.
    settle_type_findings(
        sync_session,
        project_id=seats.project_id,
        scan_config_id=None,
        findings=type_findings([seats, plan], {"payload.plan": ("number", None)}),
        checked={plan.id},
        now=T0 + timedelta(days=8),
    )
    sync_session.commit()
    sync_session.expire_all()
    assert _rows(sync_session, plan) == []
    [after] = _rows(sync_session, seats)
    assert (after.id, after.detail, after.detected_at) == (before.id, detail, detected_at)


def test_type_change_grace_is_seven_days(sync_session, seats: Variable) -> None:
    _scan(sync_session, seats, "string", T0)
    _scan(sync_session, seats, "number", T0 + timedelta(days=6))
    [row] = _rows(sync_session, seats)
    assert (row.detail["scans_checked"], row.detail["scans_disagreed"]) == (2, 1)
    _scan(sync_session, seats, "number", T0 + timedelta(days=7, minutes=1))
    assert _rows(sync_session, seats) == []


@pytest.mark.parametrize("unjudged", ["absent", "all_null", "excluded", "placeholder"])
def test_scans_type_findings_does_not_judge_are_not_agreement(
    sync_session, seats: Variable, unjudged: str
) -> None:
    """End to end: a scan that cannot judge ``seats`` neither counts nor clears its row."""
    from tripl.core.analyzers._event_generator_variables import SCAN_PROVENANCE_DESCRIPTION
    from tripl.core.property_schema import infer_property_type
    from tripl.worker.tasks.metrics.catalog_sync import _branch_variables, _detect_type_drifts

    _plan(sync_session, seats)  # checked and agreeing, so the scan does reach the rows
    # Past the grace by the wall clock, which ``_detect_type_drifts`` reads.
    _scan(sync_session, seats, "string", datetime.now(UTC) - timedelta(days=8))
    [before] = _rows(sync_session, seats)
    # A copy: the session hands back the same row object after the scan.
    before_id, before_detail = before.id, dict(before.detail)
    samples: dict[str, list[object]] = {"plan": [1, 2]}
    if unjudged == "all_null":
        samples["seats"] = [None, None]
    elif unjudged in ("excluded", "placeholder"):
        samples["seats"] = [3, 4]  # agrees with ``number``
        if unjudged == "excluded":
            seats.excluded_from_scans = True
        else:
            seats.variable_type, seats.description = "string", SCAN_PROVENANCE_DESCRIPTION
        sync_session.commit()
    # The sampler keeps only the paths it could infer a type for.
    inferred = {path: infer_property_type(values) for path, values in samples.items()}
    _detect_type_drifts(
        sync_session,
        _branch_variables(sync_session, project_id=seats.project_id, branch_id=None),
        project_id=seats.project_id,
        scan_config_id=uuid.uuid4(),
        types={"payload": {path: pair for path, pair in inferred.items() if pair is not None}},
    )
    sync_session.commit()
    sync_session.expire_all()
    [after] = _rows(sync_session, seats)
    assert (after.id, after.detail) == (before_id, before_detail)


@pytest.mark.parametrize(
    ("status", "note"),
    [("snoozed", None), ("false_positive", None), ("accepted", None), ("open", "watching")],
)
def test_triaged_rows_survive_agreeing_scans(
    sync_session, seats: Variable, status: str, note: str | None
) -> None:
    _scan(sync_session, seats, "string", T0)
    [row] = _rows(sync_session, seats)
    row.status, row.resolution_note = status, note
    sync_session.commit()
    _scan(sync_session, seats, "number", T0 + timedelta(days=30))
    [after] = _rows(sync_session, seats)
    assert (after.id, after.status, after.resolution_note) == (row.id, status, note)
    assert _aware(after.detected_at) == T0
    # An accepted row is frozen; the others still count the scan.
    assert after.detail["scans_checked"] == (1 if status == "accepted" else 2)


@pytest.mark.parametrize("status", ["snoozed", "false_positive"])
def test_triaged_rows_take_disagreeing_scans(sync_session, seats: Variable, status: str) -> None:
    _scan(sync_session, seats, "string", T0)
    [row] = _rows(sync_session, seats)
    row_id = row.id
    row.status = status
    sync_session.commit()
    _scan(sync_session, seats, "boolean", T0 + timedelta(days=2))
    [after] = _rows(sync_session, seats)
    assert (after.id, after.status) == (row_id, status)
    assert _aware(after.detected_at) == T0 + timedelta(days=2)
    assert (after.detail["scans_checked"], after.detail["scans_disagreed"]) == (2, 2)
    assert after.detail["observed_types"] == ["string", "boolean"]


def test_a_nested_then_plain_finding_starts_the_evidence_again(
    sync_session, seats: Variable
) -> None:
    from tripl.core.property_drift import Finding, settle_type_findings

    def settle(detail: dict, at: datetime) -> None:
        settle_type_findings(
            sync_session,
            project_id=seats.project_id,
            scan_config_id=None,
            findings=[Finding(seats.id, None, PropertyDriftKind.type_change, detail)],
            checked={seats.id},
            now=at,
        )
        sync_session.commit()
        sync_session.expire_all()

    settle(
        {
            "expected_type": "json",
            "observed_type": "json",
            "observed_schema": {"type": "object", "properties": {"plan": {"type": "string"}}},
            "nested_changes": [{"path": "plan", "change": "new_key"}],
        },
        T0,
    )
    settle({"expected_type": "json", "observed_type": "string", "observed_schema": None}, T0)
    [row] = _rows(sync_session, seats)
    assert "nested_changes" not in row.detail
    # The object schema the nested finding saw says nothing about a string.
    assert row.detail["observed_schema"] is None
    assert (row.detail["scans_checked"], row.detail["scans_disagreed"]) == (2, 2)
    # ... and "json" is the declared type, not one that disagreed with it.
    assert row.detail["observed_types"] == ["string"]


def test_reopened_accepted_row_resets_evidence(sync_session, seats: Variable) -> None:
    _scan(sync_session, seats, "string", T0)
    _scan(sync_session, seats, "number", T0 + timedelta(hours=1))
    _scan(sync_session, seats, "string", T0 + timedelta(hours=2))
    [row] = _rows(sync_session, seats)
    assert (row.detail["scans_checked"], row.detail["scans_disagreed"]) == (3, 2)
    row.status, row.resolved_at = "accepted", T0
    sync_session.commit()

    _scan(sync_session, seats, "boolean", T0 + timedelta(hours=3))
    [after] = _rows(sync_session, seats)
    assert (after.id, after.status, after.resolved_at) == (row.id, "open", None)
    assert (after.detail["scans_checked"], after.detail["scans_disagreed"]) == (1, 1)
    assert after.detail["observed_types"] == ["boolean"]
    assert after.detail["observed_type"] == "boolean"


def test_an_old_row_reads_as_checked_by_no_scan(sync_session, seats: Variable) -> None:
    sync_session.add(
        PropertyDrift(
            project_id=seats.project_id,
            variable_id=seats.id,
            event_id=None,
            kind="type_change",
            detail={"expected_type": "number", "observed_type": "boolean"},
            detected_at=T0,
        )
    )
    sync_session.commit()
    _scan(sync_session, seats, "string", T0 + timedelta(hours=1))
    [row] = _rows(sync_session, seats)
    assert (row.detail["scans_checked"], row.detail["scans_disagreed"]) == (1, 1)
    assert row.detail["observed_types"] == ["boolean", "string"]


def test_event_findings_still_clear_immediately(sync_session, seats: Variable) -> None:
    """Only ``type_change`` waits out a grace; ``missing_required`` and ``new_property`` do not."""
    from tripl.core.property_drift import detect_event_property_drifts
    from tripl.models.event import Event
    from tripl.models.event_type import EventType
    from tripl.models.variable_event_value_override import VariableEventValueOverride

    event_type = EventType(
        id=uuid.uuid4(),
        project_id=seats.project_id,
        name="track",
        display_name="Track",
        description="",
    )
    sync_session.add(event_type)
    sync_session.flush()
    event = Event(
        id=uuid.uuid4(),
        project_id=seats.project_id,
        branch_id=seats.branch_id,
        event_type_id=event_type.id,
        name="signup",
    )
    sync_session.add(event)
    sync_session.flush()
    sync_session.add(
        VariableEventValueOverride(
            project_id=seats.project_id,
            branch_id=seats.branch_id,
            variable_id=seats.id,
            event_id=event.id,
            required=True,
        )
    )
    sync_session.commit()
    plan = _plan(sync_session, seats)  # carried by the event, not on its list

    def run(rate: float, *, plan_seen: bool) -> None:
        contexts = {(seats.id, event.id, uuid.uuid4()): _presence(rate)}
        if plan_seen:
            contexts[(plan.id, event.id, uuid.uuid4())] = _presence(0.4)
        detect_event_property_drifts(
            sync_session,
            project_id=seats.project_id,
            branch_id=None,
            scan_config_id=None,
            contexts=contexts,
            measured_events={event.id},
            json_columns={"payload"},
        )
        sync_session.commit()

    run(0.5, plan_seen=True)
    assert [row.kind for row in _rows(sync_session, seats)] == ["missing_required"]
    assert [row.kind for row in _rows(sync_session, plan)] == ["new_property"]
    run(1.0, plan_seen=False)
    assert _rows(sync_session, seats) == []
    assert _rows(sync_session, plan) == []


def _object_property(variable: Variable) -> Variable:
    variable.variable_type = "json"
    variable.json_schema = {"type": "object", "properties": {"tier": {"type": "string"}}}
    return variable


@pytest.mark.parametrize("observed", ["string_array", "number_array"])
def test_a_scalar_array_against_an_object_schema_is_a_type_change(observed: str) -> None:
    variable = _object_property(
        Variable(id=V1, name="a", bindings=["payload.a"], excluded_from_scans=False)
    )
    [finding] = type_findings([variable], {"payload.a": (observed, None)})
    assert finding.detail == {
        "expected_type": "json",
        "observed_type": observed,
        "observed_schema": None,
    }


def test_an_object_sample_matching_the_object_schema_is_no_finding() -> None:
    variable = _object_property(
        Variable(id=V1, name="a", bindings=["payload.a"], excluded_from_scans=False)
    )
    findings = type_findings(
        [variable],
        {"payload.a": ("json", variable.json_schema)},
        object_samples={"payload.a": [{"tier": "pro"}]},
    )
    assert findings == []


@pytest.mark.parametrize("observed", ["string_array", "number_array"])
def test_a_scalar_array_keeps_an_open_object_finding(
    sync_session, seats: Variable, observed: str
) -> None:
    _object_property(seats)
    sync_session.commit()
    from tripl.core.property_drift import settle_type_findings

    # Opened by a mixed array, then a scalar array past the grace period.
    settle_type_findings(
        sync_session,
        project_id=seats.project_id,
        scan_config_id=None,
        findings=type_findings([seats], {"payload.seats": ("json", {"type": "array"})}),
        checked={seats.id},
        now=T0,
    )
    sync_session.commit()
    [before] = _rows(sync_session, seats)
    before_id = before.id
    _scan(sync_session, seats, observed, T0 + timedelta(days=8))
    [after] = _rows(sync_session, seats)
    assert after.id == before_id
    assert after.detail["observed_type"] == observed
    assert after.detail["observed_types"] == ["json", observed]
    assert after.detail["scans_disagreed"] == 2


def test_mixed_objects_leave_a_scalar_property_alone(seats: Variable) -> None:
    assert type_findings([seats], {}, mixed_objects={"payload.seats": [("string", None)]}) == []


def _array_of_objects_property(variable: Variable) -> Variable:
    variable.variable_type = "json"
    variable.json_schema = {"type": "array", "items": {"type": "object"}}
    return variable


@pytest.mark.parametrize("observed", ["string_array", "number_array"])
def test_a_scalar_array_against_an_array_of_objects_is_a_type_change(observed: str) -> None:
    variable = _array_of_objects_property(
        Variable(id=V1, name="a", bindings=["payload.a"], excluded_from_scans=False)
    )
    [finding] = type_findings([variable], {"payload.a": (observed, None)})
    assert finding.detail["observed_type"] == observed


@pytest.mark.parametrize("kind", ["scalar", "object"])
def test_an_empty_array_sample_is_neither_counted_nor_cleared(
    sync_session, seats: Variable, kind: str
) -> None:
    """The scalar rule: a sample that types nothing leaves the variable unchecked."""
    if kind == "object":
        _object_property(seats)
        sync_session.commit()
    from tripl.core.property_schema import infer_property_type

    assert infer_property_type([[], []]) is None
    _scan(sync_session, seats, "string", T0)
    _scan(sync_session, seats, None, T0 + timedelta(days=8))
    [row] = _rows(sync_session, seats)
    assert row.detail["scans_checked"] == 1


@pytest.mark.parametrize(
    ("others", "status", "written"),
    [
        ([("string", None)], 422, None),
        ([("string_array", None)], 200, ("json", None)),
        ([("json", {"type": "array"})], 200, ("json", None)),
    ],
)
def test_accepting_a_mixed_sample_writes_a_type_that_fits_or_is_refused(
    seats: Variable, others: list, status: int, written: tuple | None
) -> None:
    from fastapi import HTTPException

    from tripl.services.events.property_drift_service import _retype_target

    _object_property(seats)
    [finding] = type_findings([seats], {}, mixed_objects={"payload.seats": others})
    detail = _type_change_detail(None, finding.detail, T0)
    if status == 422:
        with pytest.raises(HTTPException) as refused:
            _retype_target(detail)
        assert refused.value.status_code == status
    else:
        assert _retype_target(detail) == written


def test_a_later_array_only_scan_keeps_the_mixed_sample(seats: Variable) -> None:
    from tripl.services.events.property_drift_service import _retype_target

    _object_property(seats)
    array = ("json", {"type": "array"})
    [mixed] = type_findings([seats], {}, mixed_objects={"payload.seats": [array]})
    [plain] = type_findings([seats], {"payload.seats": array})
    detail = _type_change_detail(_type_change_detail(None, mixed.detail, T0), plain.detail, T0)
    assert _retype_target(detail) == ("json", None)
