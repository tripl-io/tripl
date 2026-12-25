"""Property drift (F23, #306): an event's property list against what a scan saw.

Three findings, each a ``PropertyDrift`` row keyed on (variable, event, kind):

* ``new_property`` — the event carried a JSON path whose variable is not on
  its property list. Only for events whose list names at least one property:
  an empty list means "not described yet", not "carries nothing".
* ``missing_required`` — a required entry's presence rate fell below the
  event's threshold, or the path was absent from every row of the event.
* ``type_change`` — the sampled values of a typed variable are of a kind its
  type does not admit. Per variable, ``event_id`` NULL: the sampler reads the
  whole scan config and cannot attribute a value to an event. One sample may
  agree and the next disagree, so the row stays across scans and counts them
  (``settle_type_findings``) rather than clearing on the first agreement.

The scan never writes the property list (a user-owned table): drift is how it
reports disagreement. Rows are refreshed in place; ``status`` is never touched
except that an ``accepted`` row reopens when the finding comes back, since
accepting changes the plan so that the finding cannot recur on its own.

Several scan configs can feed one event and disagree about it. A row belongs to
the config that last found it, since alerts and notifications go out through the
owner's collection. Another config that does not find it leaves the row alone;
a row whose config was deleted is cleared by any scan that measured it.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from tripl.core.analyzers._event_generator_variables import (
    SCAN_PROVENANCE_DESCRIPTION,
    VariableIndex,
)
from tripl.core.bucketing import to_utc
from tripl.core.property_schema import (
    merge_nested_changes,
    object_schema_changes,
    union_object_schemas,
)
from tripl.models.event import Event
from tripl.models.property_drift import PropertyDrift, PropertyDriftKind
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED, SCHEMA_DRIFT_STATUS_OPEN
from tripl.models.variable import Variable, VariableType
from tripl.models.variable_event_value_override import VariableEventValueOverride

# Owner decision 6 sets the threshold per event; this is what an event that
# sets none gets. A property carried on 95% of occurrences is one the event is
# meant to carry and a tracking bug drops now and then.
DEFAULT_REQUIRED_PRESENCE = 0.95

# How long a type change must go without a disagreeing scan before an agreeing
# one clears it. Each scan judges a small sample, so a type that disagrees now
# and then agrees in one sample, disagrees in the next; clearing on the first
# agreement would turn one finding into a new row, and a new alert, per scan.
TYPE_CHANGE_CLEAR_GRACE = timedelta(days=7)

# The observed type a variable type admits besides its own: a string may hold
# dates, a date-time may be sampled as a bare date, and ``json`` is any
# container. The frontend mirrors this table (``ALSO_ADMITS`` in
# ``frontend/src/lib/propertyDrift.ts``) to name the type Accept writes: change
# both together.
_ALSO_ADMITS: dict[str, frozenset[str]] = {
    "string": frozenset({"date", "datetime"}),
    "datetime": frozenset({"date"}),
    "json": frozenset({"string_array", "number_array"}),
}


def effective_threshold(event_threshold: float | None) -> float:
    return DEFAULT_REQUIRED_PRESENCE if event_threshold is None else event_threshold


def type_admits(expected: str, observed: str) -> bool:
    return expected == observed or observed in _ALSO_ADMITS.get(expected, frozenset())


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
    """Whether the variable's type is a claim worth checking values against.

    A scan-minted variable that is still ``string`` with no schema has no type
    anyone chose: F23.4 types it once from its first samples, and one observed
    before that keeps the placeholder. Reporting every number under it as a
    type change would bury the real ones.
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
    """The per-event findings of one run. Pure.

    ``presence``: (variable, event) -> rate this run measured.
    ``measured_events``: events whose rows all carried counts, so absence
    from ``presence`` means the path was carried by none of its rows.
    ``entries``: event -> {variable -> required}, the property list.
    ``json_variables``: variables bound to a JSON path of a column this run
    read; a required entry for any other variable cannot be judged here.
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
        row.scan_config_id = scan_config_id
        row.detected_at = now
    return len(findings)


def detect_event_property_drifts(
    session: Session,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    scan_config_id: uuid.UUID | None,
    contexts: Mapping[tuple[uuid.UUID, uuid.UUID, uuid.UUID], Mapping[str, Any]],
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

    # Also what narrows ``measured_events`` to events that still exist: a
    # group rule may have merged one away after its presence was measured.
    thresholds: dict[uuid.UUID, float | None] = {
        event_id: threshold
        for event_id, threshold in session.execute(
            select(Event.id, Event.required_presence_threshold).where(
                Event.id.in_(list(measured_events))
            )
        )
    }
    measured_events = set(thresholds)
    presence: dict[tuple[uuid.UUID, uuid.UUID], float] = {}
    for (variable_id, event_id, _field_id), context in contexts.items():
        rate = context.get("presence_rate")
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
    """Delete untriaged rows, this scan's or unowned, that it no longer finds.

    An ``open`` row with no note carries nothing a person wrote, so when its
    condition has gone — the property reached its threshold, or someone put
    it on the list by hand — it goes too, rather than counting as open for
    the retention window. Snoozed, false-positive and accepted rows are
    triage, and stay. ``scope`` is what this run measured; rows outside it
    are left alone.
    """
    stale = [
        row
        for row in session.execute(
            select(PropertyDrift).where(
                PropertyDrift.project_id == project_id,
                or_(
                    PropertyDrift.scan_config_id == scan_config_id,
                    PropertyDrift.scan_config_id.is_(None),
                ),
                PropertyDrift.kind.in_([kind.value for kind in kinds]),
                PropertyDrift.status == SCHEMA_DRIFT_STATUS_OPEN,
                PropertyDrift.resolution_note.is_(None),
                scope,
            )
        ).scalars()
        if (row.variable_id, row.event_id, row.kind) not in still_found
    ]
    for row in stale:
        session.delete(row)
    return len(stale)


def _type_change_detail(
    previous: Mapping[str, Any] | None, found: Mapping[str, Any], now: datetime
) -> dict[str, Any]:
    """A disagreeing scan's detail, folded into what the row already holds.

    ``previous`` is ``None`` for a row this scan opens or reopens, whose
    evidence starts here. A row written before the counters existed reads as
    checked by no scan, its one observed type the one it names. A nested
    finding (keys inside an object) and a plain one (the whole value of another
    type) describe different schemas, so when the shape changes the nested
    changes, the observed schema and the observed types start again; the
    counts carry on.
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
    """Write one scan's ``type_change`` findings into the rows that carry them.

    ``checked``: the variables this scan inferred a type for. Each keeps one
    row across scans: a disagreeing scan updates it (same id, so an alert's
    cooldown and incident follow it) and folds its evidence in; an agreeing
    scan only counts itself. An open row nobody wrote a note on is deleted
    when its owner (any scan, if it has none) agrees and no scan has disagreed for
    ``TYPE_CHANGE_CLEAR_GRACE``. Variables outside ``checked`` are left alone.
    Snoozed and false-positive rows are triage and stay; an accepted row
    freezes, and reopens with fresh evidence when its finding comes back.
    Returns how many findings were written.
    """
    findings = [f for f in findings if f.kind is PropertyDriftKind.type_change]
    found = {finding.variable_id: finding for finding in findings}
    scope = set(checked) | set(found)
    if not scope:
        return 0
    now = to_utc(now) if now is not None else datetime.now(UTC)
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
    for variable_id, finding in found.items():
        row = existing.get(variable_id)
        if row is None:
            row = PropertyDrift(
                project_id=project_id,
                variable_id=variable_id,
                event_id=None,
                kind=PropertyDriftKind.type_change.value,
            )
            session.add(row)
            previous = None
        else:
            previous = None if _reopen_if_accepted(row) else row.detail
        # A new dict every time: SQLAlchemy does not see a JSON value change
        # in place.
        row.detail = _type_change_detail(previous, finding.detail, now)
        row.scan_config_id = scan_config_id
        row.detected_at = now
    for variable_id, row in existing.items():
        # Every row loaded is in ``found`` or in ``checked``; what is left
        # here was checked and agreed.
        if variable_id in found:
            continue
        if row.status == SCHEMA_DRIFT_STATUS_ACCEPTED:
            continue
        if (
            row.scan_config_id in (None, scan_config_id)
            and row.status == SCHEMA_DRIFT_STATUS_OPEN
            and row.resolution_note is None
            and row.detected_at is not None
            and now - to_utc(row.detected_at) > TYPE_CHANGE_CLEAR_GRACE
        ):
            session.delete(row)
            continue
        detail = dict(row.detail or {})
        detail["scans_checked"] = int(detail.get("scans_checked") or 0) + 1
        row.detail = detail
    return len(findings)


def _object_finding(
    variable: Variable,
    inferred: tuple[str, dict[str, Any] | None],
    samples: Sequence[object],
) -> Finding | None:
    """Key drift of an object property's sampled objects (F23.4e), or ``None``.

    A ``json`` variable admits any container, so a whole object turning into
    an array is reported here, and so is each nested key that disagrees with
    the sub-schema: new, missing though required, or of another type. It is a
    ``type_change`` (the variable's schema no longer describes its values)
    whose ``nested_changes`` say where; ``observed_schema`` is the stored one
    with the changes applied, which accepting writes.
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
    """``type_change`` findings for variables whose samples disagree. Pure.

    ``observed``: raw token (``column.path``) -> the inferred type pair.
    ``object_samples``: raw token -> the decoded objects sampled for it, which
    an object property's sub-schema is checked against. ``mixed_objects``: raw
    token -> the type pairs of what was sampled beside objects, in a sample that
    mixes the two and so has no type in ``observed``.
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
