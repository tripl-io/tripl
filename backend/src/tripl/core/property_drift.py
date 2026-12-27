"""Property drift detection comparing event property lists against scanned data.

Three ``PropertyDrift`` kinds keyed on ``(variable_id, event_id, kind)``:
- ``new_property``: observed path missing from a non-empty event property list.
- ``missing_required``: required property presence rate below the event threshold.
- ``type_change``: sampled values violate the variable type (``event_id`` is NULL).

Scans never edit property lists; rows update in place, reopening ``accepted`` rows
if the drift recurs. Ownership is tracked per scan in ``property_drift_scans``: a
scan that stops seeing a drift drops only its own ownership, and an untriaged open
row is deleted only when no owning scan that still watches it remains (unowned rows
are cleared by any scan).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from tripl.core.analyzers._event_generator_variables import (
    SCAN_PROVENANCE_DESCRIPTION,
    PendingVariableContexts,
    VariableIndex,
)
from tripl.core.bucketing import to_utc
from tripl.core.bulk_rows import upsert
from tripl.core.id_chunks import chunked
from tripl.core.intervals import INTERVALS
from tripl.core.property_schema import (
    merge_nested_changes,
    object_schema_changes,
    type_admits,
    union_object_schemas,
)
from tripl.models.event import Event
from tripl.models.property_drift import PropertyDrift, PropertyDriftKind, PropertyDriftScan
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED, SCHEMA_DRIFT_STATUS_OPEN
from tripl.models.variable import Variable, VariableType
from tripl.models.variable_event_value_override import VariableEventValueOverride

# Default presence threshold for events that set none (95% tolerates occasional
# tracking drops while catching consistently missing required properties).
DEFAULT_REQUIRED_PRESENCE = 0.95

# How long a type change must go without a disagreeing scan before an agreeing
# one clears it. Each scan judges a small sample, so a type that disagrees now
# and then agrees in one sample, disagrees in the next; clearing on the first
# agreement would turn one finding into a new row, and a new alert, per scan.
TYPE_CHANGE_CLEAR_GRACE = timedelta(days=7)

# How long an owning scan may go without seeing a drift before another scan's clean
# run stops waiting for it: this, or that many of its own intervals if longer. Twice
# the grace, so a scan that still runs settles its own type change first.
_OWNER_LAPSES_AFTER = TYPE_CHANGE_CLEAR_GRACE * 2
_OWNER_LAPSES_AFTER_INTERVALS = 3


def effective_threshold(event_threshold: float | None) -> float:
    return DEFAULT_REQUIRED_PRESENCE if event_threshold is None else event_threshold


def admitting_type(observed_types: Sequence[str]) -> str | None:
    """The one variable type admitting every observed type, or ``None``.

    An observed type is preferred over a wider one nobody saw: a date beside a
    date-time is ``datetime``, not ``string``.
    """
    for candidate in (*observed_types, *(kind.value for kind in VariableType)):
        if all(type_admits(candidate, observed) for observed in observed_types):
            return candidate
    return None


def is_typed_by_hand_or_scan(variable: Variable) -> bool:
    """Return whether the variable has a real type worth checking values against.

    Scan-minted variables that are still untyped placeholders (``string``, no
    schema, scan provenance description) are skipped to avoid noisy type drift.
    """
    return not (
        variable.variable_type == "string"
        and variable.json_schema is None
        and variable.description == SCAN_PROVENANCE_DESCRIPTION
    )


@dataclass(frozen=True)
class Finding:
    variable_id: uuid.UUID
    event_id: uuid.UUID | None
    kind: PropertyDriftKind
    detail: dict[str, Any]


def event_findings(
    *,
    presence: Mapping[tuple[uuid.UUID, uuid.UUID], float],
    measured_events: Collection[uuid.UUID],
    entries: Mapping[uuid.UUID, Mapping[uuid.UUID, bool]],
    thresholds: Mapping[uuid.UUID, float | None],
    json_variables: Collection[uuid.UUID],
) -> list[Finding]:
    """Compute per-event property drift findings for one scan run.

    ``presence`` maps ``(variable_id, event_id)`` to the observed rate. ``measured_events``
    must hold only events whose presence was measured: a path missing from ``presence`` counts
    as rate 0 for them. ``entries`` maps ``event_id`` to ``{variable_id: required}``.
    ``json_variables`` limits ``missing_required`` checks to paths read in this run.
    """
    findings: list[Finding] = []
    for event_id in sorted(measured_events, key=str):
        listed = entries.get(event_id, {})
        threshold = effective_threshold(thresholds.get(event_id))
        if listed:
            for (variable_id, observed_event), rate in sorted(
                presence.items(), key=lambda item: (str(item[0][0]), str(item[0][1]))
            ):
                if observed_event == event_id and variable_id not in listed:
                    findings.append(
                        Finding(
                            variable_id,
                            event_id,
                            PropertyDriftKind.new_property,
                            {"presence_rate": rate},
                        )
                    )
        for variable_id, required in sorted(listed.items(), key=lambda item: str(item[0])):
            if not required or variable_id not in json_variables:
                continue
            rate = presence.get((variable_id, event_id), 0.0)
            if rate < threshold:
                findings.append(
                    Finding(
                        variable_id,
                        event_id,
                        PropertyDriftKind.missing_required,
                        {"presence_rate": rate, "threshold": threshold},
                    )
                )
    return findings


def _reopen_if_accepted(row: PropertyDrift) -> bool:
    """Reopen an accepted row whose finding came back; whether it was one."""
    if row.status != SCHEMA_DRIFT_STATUS_ACCEPTED:
        return False
    # Acceptance changed the plan so this finding could not recur; that it did
    # is new.
    row.status = SCHEMA_DRIFT_STATUS_OPEN
    row.resolved_at = None
    row.resolved_by = None
    return True


def _record_scan_ownership(
    session: Session,
    *,
    drifts: Sequence[PropertyDrift],
    scan_config_id: uuid.UUID | None,
    seen_at: datetime,
) -> None:
    """Stamp ``scan_config_id`` as an owner of every row in ``drifts``."""
    if scan_config_id is None or not drifts:
        return
    # Flush newly added ``PropertyDrift`` rows so UUID defaults are populated
    # and parent rows exist before inserting child FK rows.
    session.flush()
    rows = [
        {
            "property_drift_id": drift_id,
            "scan_config_id": scan_config_id,
            "last_seen_at": seen_at,
        }
        for drift_id in dict.fromkeys(row.id for row in drifts)
    ]
    upsert(
        session,
        PropertyDriftScan,
        rows,
        keys=["property_drift_id", "scan_config_id"],
        update=lambda excluded: {"last_seen_at": excluded["last_seen_at"]},
    )


def load_drift_owners(
    session: Session, drift_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, dict[uuid.UUID, datetime]]:
    """Map each owned ``PropertyDrift`` id to its ``{scan_config_id: last_seen_at}``."""
    owners: dict[uuid.UUID, dict[uuid.UUID, datetime]] = defaultdict(dict)
    for batch in chunked(list(dict.fromkeys(drift_ids))):
        for drift_id, owner_id, last_seen_at in session.execute(
            select(
                PropertyDriftScan.property_drift_id,
                PropertyDriftScan.scan_config_id,
                PropertyDriftScan.last_seen_at,
            ).where(PropertyDriftScan.property_drift_id.in_(batch))
        ).all():
            owners[drift_id][owner_id] = last_seen_at
    return dict(owners)


def _lapsed_scans(
    session: Session, owners: Mapping[uuid.UUID, Mapping[uuid.UUID, datetime]], now: datetime
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    """The ``(drift, scan)`` ownerships whose scan no longer watches the drift.

    A scan releases its ownership only by running and not finding the drift. One that
    lost its schedule, or that has not seen the drift for several of its own
    intervals, never will, and would keep a fixed drift and its incident open.
    """
    scan_ids = {scan_id for seen in owners.values() for scan_id in seen}
    intervals: dict[uuid.UUID, str | None] = {}
    for batch in chunked(list(scan_ids)):
        for scan_id, interval, time_column in session.execute(
            select(ScanConfig.id, ScanConfig.interval, ScanConfig.time_column).where(
                ScanConfig.id.in_(batch)
            )
        ).all():
            intervals[scan_id] = interval if time_column is not None else None

    def lapsed(scan_id: uuid.UUID, last_seen_at: datetime) -> bool:
        spec = INTERVALS.get(intervals.get(scan_id) or "")
        if spec is None:
            return True
        return now - to_utc(last_seen_at) > max(
            _OWNER_LAPSES_AFTER, spec.delta * _OWNER_LAPSES_AFTER_INTERVALS
        )

    return {
        (drift_id, scan_id)
        for drift_id, seen in owners.items()
        for scan_id, last_seen_at in seen.items()
        if lapsed(scan_id, last_seen_at)
    }


def upsert_findings(
    session: Session,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    findings: Iterable[Finding],
) -> int:
    """Write the findings, refreshing a row that exists. Returns how many."""
    findings = list(findings)
    if not findings:
        return 0
    variable_ids = {finding.variable_id for finding in findings}
    existing = {
        (row.variable_id, row.event_id, row.kind): row
        for row in session.execute(
            select(PropertyDrift).where(
                PropertyDrift.project_id == project_id,
                PropertyDrift.variable_id.in_(variable_ids),
            )
        ).scalars()
    }
    now = datetime.now(UTC)
    written: list[PropertyDrift] = []
    for finding in findings:
        row = existing.get((finding.variable_id, finding.event_id, finding.kind.value))
        if row is None:
            row = PropertyDrift(
                project_id=project_id,
                variable_id=finding.variable_id,
                event_id=finding.event_id,
                kind=finding.kind.value,
            )
            session.add(row)
            existing[(finding.variable_id, finding.event_id, finding.kind.value)] = row
        else:
            _reopen_if_accepted(row)
        row.detail = dict(finding.detail)
        row.detected_at = now
        written.append(row)
    _record_scan_ownership(
        session,
        drifts=written,
        scan_config_id=scan_config_id,
        seen_at=now,
    )
    return len(findings)


def detect_event_property_drifts(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    scan_config_id: uuid.UUID | None,
    contexts: PendingVariableContexts,
    measured_events: Collection[uuid.UUID],
    json_columns: Collection[str],
) -> int:
    """Run ``event_findings`` over one ``generate_events`` pass and store them."""
    if not measured_events:
        return 0
    entries: dict[uuid.UUID, dict[uuid.UUID, bool]] = {}
    for variable_id, event_id, required in session.execute(
        select(
            VariableEventValueOverride.variable_id,
            VariableEventValueOverride.event_id,
            VariableEventValueOverride.required,
        ).where(VariableEventValueOverride.event_id.in_(list(measured_events)))
    ):
        entries.setdefault(event_id, {})[variable_id] = required

    thresholds: dict[uuid.UUID, float | None] = {
        event_id: threshold
        for event_id, threshold in session.execute(
            select(Event.id, Event.required_presence_threshold).where(
                Event.id.in_(list(measured_events))
            )
        )
    }
    presence: dict[tuple[uuid.UUID, uuid.UUID], float] = {}
    for (variable_id, event_id, _field_id), context in contexts.items():
        rate = context.presence_rate
        if rate is None or event_id not in measured_events:
            continue
        key = (variable_id, event_id)
        presence[key] = max(presence.get(key, 0.0), float(rate))

    required_ids = {
        variable_id for listed in entries.values() for variable_id, req in listed.items() if req
    }
    json_variables: set[uuid.UUID] = set()
    if required_ids:
        columns = frozenset(json_columns)
        # An excluded variable gets no contexts, so it would read as never
        # carried; the exclusion is an instruction to stop judging it.
        query = select(Variable).where(
            Variable.id.in_(required_ids), Variable.excluded_from_scans.is_(False)
        )
        if branch_id is not None:
            query = query.where(Variable.branch_id == branch_id)
        for variable in session.execute(query).scalars():
            if any(
                token.partition(".")[0] in columns and token.partition(".")[2]
                for token in VariableIndex.source_tokens_of(variable)
            ):
                json_variables.add(variable.id)

    findings = event_findings(
        presence=presence,
        measured_events=measured_events,
        entries=entries,
        thresholds=thresholds,
        json_variables=json_variables,
    )
    clear_stale_findings(
        session,
        project_id=project_id,
        scan_config_id=scan_config_id,
        kinds=(PropertyDriftKind.new_property, PropertyDriftKind.missing_required),
        scope=PropertyDrift.event_id.in_(list(measured_events)),
        still_found={(f.variable_id, f.event_id, f.kind.value) for f in findings},
    )
    return upsert_findings(
        session, project_id=project_id, scan_config_id=scan_config_id, findings=findings
    )


def clear_stale_findings(
    session: Session,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    kinds: Collection[PropertyDriftKind],
    scope: ColumnElement[bool],
    still_found: Collection[tuple[uuid.UUID, uuid.UUID | None, str]],
) -> int:
    """Drop this scan's ownership of untriaged open rows no longer found in ``scope``.

    Deletes the drift row only when no other owner still watches it (unowned rows
    are deleted by any scan). Keeps snoozed, false-positive, accepted, and noted rows.
    """
    candidates = [
        row
        for row in session.execute(
            select(PropertyDrift).where(
                PropertyDrift.project_id == project_id,
                PropertyDrift.kind.in_([kind.value for kind in kinds]),
                PropertyDrift.status == SCHEMA_DRIFT_STATUS_OPEN,
                PropertyDrift.resolution_note.is_(None),
                scope,
            )
        ).scalars()
        if (row.variable_id, row.event_id, row.kind) not in still_found
    ]
    if not candidates:
        return 0
    owners_map = load_drift_owners(session, [row.id for row in candidates])
    lapsed = _lapsed_scans(session, owners_map, datetime.now(UTC))
    cleared = 0
    drop_ownership_ids: list[uuid.UUID] = []
    for row in candidates:
        owners = owners_map.get(row.id, {})
        if not owners:
            session.delete(row)
            cleared += 1
        elif scan_config_id is not None and scan_config_id in owners:
            if all(owner == scan_config_id or (row.id, owner) in lapsed for owner in owners):
                session.delete(row)
                cleared += 1
            else:
                drop_ownership_ids.append(row.id)
    if drop_ownership_ids and scan_config_id is not None:
        session.execute(
            delete(PropertyDriftScan).where(
                PropertyDriftScan.property_drift_id.in_(drop_ownership_ids),
                PropertyDriftScan.scan_config_id == scan_config_id,
            )
        )
    return cleared


def _type_change_detail(
    previous: Mapping[str, Any] | None, found: Mapping[str, Any], now: datetime
) -> dict[str, Any]:
    """Merge a disagreeing scan's detail into the row's existing ``detail``.

    Starts fresh evidence when ``previous`` is ``None`` (new or reopened row);
    missing counters default to 0. When switching between nested-key drift and
    whole-value drift, resets nested changes, schema, and types while keeping counts.
    """
    observed_type = found["observed_type"]
    detail = dict(found)
    shape_changed = previous is not None and bool(previous.get("nested_changes")) != bool(
        found.get("nested_changes")
    )
    if previous is None or shape_changed:
        nested = merge_nested_changes([], found.get("nested_changes") or [])
    else:
        detail["observed_schema"] = union_object_schemas(
            previous.get("observed_schema"), found.get("observed_schema")
        )
        nested = merge_nested_changes(
            previous.get("nested_changes") or [], found.get("nested_changes") or []
        )
    if previous is None:
        detail["observed_types"] = list(found.get("observed_types") or [observed_type])
        detail["scans_checked"] = 1
        detail["scans_disagreed"] = 1
    else:
        # "json" beside "string" would name the declared type as one of the
        # types that disagreed with it.
        observed_types = (
            []
            if shape_changed
            else list(
                previous.get("observed_types") or [previous.get("observed_type") or observed_type]
            )
        )
        for seen in found.get("observed_types") or [observed_type]:
            if seen not in observed_types:
                observed_types.append(seen)
        detail["observed_types"] = observed_types
        if not shape_changed and previous.get("mixed_sample"):
            detail["mixed_sample"] = True
        detail["scans_checked"] = int(previous.get("scans_checked") or 0) + 1
        detail["scans_disagreed"] = int(previous.get("scans_disagreed") or 0) + 1
    if nested:
        detail["nested_changes"] = nested
    detail["last_disagreed"] = now.isoformat()
    return detail


def settle_type_findings(
    session: Session,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    findings: Iterable[Finding],
    checked: Collection[uuid.UUID],
    now: datetime | None = None,
) -> int:
    """Upsert ``type_change`` findings and settle agreeing variables in ``checked``.

    Disagreeing scans update rows in place (keeping ids for alerts) and reopen
    accepted rows. Agreeing scans increment counts and delete untriaged open rows
    owned by this scan (or unowned) after ``TYPE_CHANGE_CLEAR_GRACE``.
    """
    findings = [f for f in findings if f.kind is PropertyDriftKind.type_change]
    found = {finding.variable_id: finding for finding in findings}
    scope = set(checked) | set(found)
    if not scope:
        return 0
    now = to_utc(now) if now is not None else datetime.now(UTC)
    # The catalog lock is not held here, so another scan may be inserting the same new
    # drift: wait for it and take its row over, or this whole run fails on the unique key.
    upsert(
        session,
        PropertyDrift,
        [
            {
                "id": uuid.uuid4(),
                "project_id": project_id,
                "variable_id": variable_id,
                "kind": PropertyDriftKind.type_change.value,
                "detected_at": now,
            }
            for variable_id in sorted(found, key=str)
        ],
        keys=["variable_id", "kind"],
        update=["kind"],
        index_where=PropertyDrift.event_id.is_(None),
    )
    existing = {
        row.variable_id: row
        for row in session.execute(
            select(PropertyDrift).where(
                PropertyDrift.project_id == project_id,
                PropertyDrift.kind == PropertyDriftKind.type_change.value,
                PropertyDrift.event_id.is_(None),
                PropertyDrift.variable_id.in_(scope),
            )
        ).scalars()
    }
    written_rows: list[PropertyDrift] = []
    for variable_id, finding in found.items():
        row = existing[variable_id]
        # An empty detail is a row inserted just above.
        previous = None if _reopen_if_accepted(row) else row.detail or None
        # A new dict every time: SQLAlchemy does not see a JSON value change
        # in place.
        row.detail = _type_change_detail(previous, finding.detail, now)
        row.detected_at = now
        written_rows.append(row)
    _record_scan_ownership(
        session,
        drifts=written_rows,
        scan_config_id=scan_config_id,
        seen_at=now,
    )

    agreeing = [
        row
        for variable_id, row in existing.items()
        if variable_id not in found and row.status != SCHEMA_DRIFT_STATUS_ACCEPTED
    ]
    owners_map = load_drift_owners(session, [row.id for row in agreeing])
    lapsed = _lapsed_scans(session, owners_map, now)
    drop_ownership_ids: list[uuid.UUID] = []
    for row in agreeing:
        if row.status == SCHEMA_DRIFT_STATUS_OPEN and row.resolution_note is None:
            owners = owners_map.get(row.id, {})
            if not owners:
                if (
                    row.detected_at is not None
                    and now - to_utc(row.detected_at) > TYPE_CHANGE_CLEAR_GRACE
                ):
                    session.delete(row)
                    continue
            elif (
                scan_config_id is not None
                and scan_config_id in owners
                and now - to_utc(owners[scan_config_id]) > TYPE_CHANGE_CLEAR_GRACE
            ):
                if all(owner == scan_config_id or (row.id, owner) in lapsed for owner in owners):
                    session.delete(row)
                    continue
                drop_ownership_ids.append(row.id)
        detail = dict(row.detail or {})
        detail["scans_checked"] = int(detail.get("scans_checked") or 0) + 1
        row.detail = detail
    if drop_ownership_ids and scan_config_id is not None:
        session.execute(
            delete(PropertyDriftScan).where(
                PropertyDriftScan.property_drift_id.in_(drop_ownership_ids),
                PropertyDriftScan.scan_config_id == scan_config_id,
            )
        )
    return len(findings)


def _object_finding(
    variable: Variable,
    inferred: tuple[str, dict[str, Any] | None],
    samples: Sequence[object],
) -> Finding | None:
    """Return container or nested-key ``type_change`` drift for a ``json`` variable.

    Flags object-versus-array switches and nested key drift (new, missing required,
    or type mismatch). ``observed_schema`` carries the merged schema that Accept writes.
    """
    schema = variable.json_schema
    if variable.variable_type != "json" or not schema:
        return None
    observed_schema = inferred[1] or {}
    expected_kind, observed_kind = schema.get("type"), observed_schema.get("type")
    kinds = {expected_kind, observed_kind}
    # A scalar array infers as its own type, with no schema to read a kind off.
    scalar_array = inferred[0] in ("string_array", "number_array")
    # An array of objects, too, is no longer one when its items are scalars.
    holds_objects = expected_kind == "object" or (
        expected_kind == "array" and (schema.get("items") or {}).get("type") == "object"
    )
    if kinds == {"object", "array"} or (holds_objects and scalar_array):
        return Finding(
            variable.id,
            None,
            PropertyDriftKind.type_change,
            {
                "expected_type": "json",
                "observed_type": inferred[0],
                "observed_schema": inferred[1],
            },
        )
    if expected_kind != "object" or not samples:
        return None
    changes, merged = object_schema_changes(schema, samples)
    if not changes:
        return None
    return Finding(
        variable.id,
        None,
        PropertyDriftKind.type_change,
        {
            "expected_type": "json",
            "observed_type": "json",
            "observed_schema": merged,
            "nested_changes": changes,
        },
    )


def judged_token(
    variable: Variable,
    observed: Collection[str],
    mixed_objects: Collection[str],
) -> str | None:
    """The token ``type_findings`` judges *variable* on, or ``None``.

    A mixed sample is judged for an object property alone.
    """
    holds_object = (
        variable.variable_type == "json" and (variable.json_schema or {}).get("type") == "object"
    )
    return next(
        (
            token
            for token in VariableIndex.source_tokens_of(variable)
            if token in observed or (holds_object and token in mixed_objects)
        ),
        None,
    )


def type_findings(
    variables: Iterable[Variable],
    observed: Mapping[str, tuple[str, dict[str, Any] | None]],
    *,
    object_samples: Mapping[str, Sequence[object]] | None = None,
    mixed_objects: Mapping[str, Sequence[tuple[str, dict[str, Any] | None]]] | None = None,
) -> list[Finding]:
    """Compute ``type_change`` findings for variables whose samples disagree.

    ``observed`` maps raw ``column.path`` tokens to inferred ``(type, schema)``.
    ``object_samples`` gives decoded objects for sub-schema checks.
    ``mixed_objects`` gives non-object types seen alongside objects.
    """
    object_samples = object_samples or {}
    mixed_objects = mixed_objects or {}
    findings: list[Finding] = []
    for variable in variables:
        if variable.excluded_from_scans or not is_typed_by_hand_or_scan(variable):
            continue
        token = judged_token(variable, observed, mixed_objects)
        if token is None:
            continue
        mixed: dict[str, Any] = {}
        inferred = observed.get(token)
        if inferred is None:
            others = mixed_objects[token]
            inferred = others[0]
            # The objects were seen too, so Accept must write a type that fits
            # them as well as the rest, or be refused.
            names = [name for name, _schema in others if name != "json"]
            mixed = {"observed_types": ["json", *names], "mixed_sample": True}
        if token in observed and type_admits(variable.variable_type, inferred[0]):
            nested = _object_finding(variable, inferred, object_samples.get(token, ()))
            if nested is not None:
                findings.append(nested)
            continue
        findings.append(
            Finding(
                variable.id,
                None,
                PropertyDriftKind.type_change,
                {
                    "expected_type": variable.variable_type,
                    "observed_type": inferred[0],
                    "observed_schema": inferred[1],
                    **mixed,
                },
            )
        )
    return findings
