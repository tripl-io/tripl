"""Shared multi-scan ownership helpers for property and value drifts.

Both drift families track owning scan configs in a join table
(``property_drift_scans`` and ``variable_value_drift_scans``) so multiple scans
seeing the same drift share one row and one project-global alert state.

A property drift's scan releases its ownership once it stops finding the drift. A
value drift's scan never does, because not seeing a value is no evidence: there the
ownership counts as current only inside the retention window
(:func:`current_owner_clause`), and holds the values that scan last saw.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple, Protocol

from sqlalchemy import ColumnElement, Delete, delete, exists, literal, select, true, update
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from tripl.core.bucketing import to_utc
from tripl.core.bulk_rows import upsert
from tripl.core.drift_activity import retention_cutoff
from tripl.core.id_chunks import chunked
from tripl.core.intervals import INTERVALS
from tripl.models.property_drift import PropertyDrift, PropertyDriftScan
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_ACCEPTED, SCHEMA_DRIFT_STATUS_OPEN
from tripl.models.variable_value_drift import VariableValueDrift, VariableValueDriftScan


class _ScanRow(Protocol):
    scan_config_id: uuid.UUID
    last_seen_at: datetime


class _OwnedDrift[ScanT: _ScanRow](Protocol):
    id: uuid.UUID
    scans: list[ScanT]


@dataclass(frozen=True)
class DriftScanTable[DriftT, ScanT]:
    """Describes one drift model and its scan-ownership join table."""

    drift_model: type[DriftT]
    scan_model: type[ScanT]
    drift_id_column: InstrumentedAttribute[uuid.UUID]
    scan_config_id_column: InstrumentedAttribute[uuid.UUID]
    last_seen_at_column: InstrumentedAttribute[datetime]
    drift_id_attr: str
    # Whether an ownership stops counting once it leaves the retention window.
    ownership_expires: bool


PROPERTY_DRIFT_SCANS = DriftScanTable(
    drift_model=PropertyDrift,
    scan_model=PropertyDriftScan,
    drift_id_column=PropertyDriftScan.property_drift_id,
    scan_config_id_column=PropertyDriftScan.scan_config_id,
    last_seen_at_column=PropertyDriftScan.last_seen_at,
    drift_id_attr="property_drift_id",
    ownership_expires=False,
)

VALUE_DRIFT_SCANS = DriftScanTable(
    drift_model=VariableValueDrift,
    scan_model=VariableValueDriftScan,
    drift_id_column=VariableValueDriftScan.variable_value_drift_id,
    scan_config_id_column=VariableValueDriftScan.scan_config_id,
    last_seen_at_column=VariableValueDriftScan.last_seen_at,
    drift_id_attr="variable_value_drift_id",
    ownership_expires=True,
)


class ValueSighting(NamedTuple):
    """What one owning scan last saw of a value drift."""

    scan_config_id: uuid.UUID
    last_seen_at: datetime
    observed_values: list[str]


def current_owner_clause(
    table: DriftScanTable[Any, Any], now: datetime | None = None
) -> ColumnElement[bool]:
    """Ownerships that still count at ``now`` (default: the current time)."""
    if not table.ownership_expires:
        return true()
    return table.last_seen_at_column >= retention_cutoff(now)


def record_drift_owners(
    session: Session,
    table: DriftScanTable[Any, Any],
    *,
    drift_ids: Collection[uuid.UUID],
    scan_config_id: uuid.UUID | None,
    seen_at: datetime,
    observed_values: Mapping[uuid.UUID, list[str]] | None = None,
) -> None:
    """Stamp ``scan_config_id`` as an owner of every drift id in ``drift_ids``.

    ``observed_values`` holds the scan's values per drift id, for value drifts only.
    """
    unique_ids = list(dict.fromkeys(drift_ids))
    if scan_config_id is None or not unique_ids:
        return
    rows = [
        {
            table.drift_id_attr: drift_id,
            "scan_config_id": scan_config_id,
            "last_seen_at": seen_at,
            **({} if observed_values is None else {"observed_values": observed_values[drift_id]}),
        }
        for drift_id in unique_ids
    ]
    upsert(
        session,
        table.scan_model,
        rows,
        keys=[table.drift_id_attr, "scan_config_id"],
        update=["last_seen_at", *(() if observed_values is None else ("observed_values",))],
    )


def load_drift_owners(
    session: Session,
    table: DriftScanTable[Any, Any],
    drift_ids: Collection[uuid.UUID],
    *where: ColumnElement[bool],
) -> dict[uuid.UUID, dict[uuid.UUID, datetime]]:
    """Map each owned drift id to its ``{scan_config_id: last_seen_at}``.

    ``where`` narrows the ownerships read, usually by :func:`current_owner_clause`.
    """
    owners: dict[uuid.UUID, dict[uuid.UUID, datetime]] = defaultdict(dict)
    for batch in chunked(list(dict.fromkeys(drift_ids))):
        for drift_id, owner_id, last_seen_at in session.execute(
            select(
                table.drift_id_column,
                table.scan_config_id_column,
                table.last_seen_at_column,
            ).where(table.drift_id_column.in_(batch), *where)
        ).all():
            owners[drift_id][owner_id] = last_seen_at
    return dict(owners)


def load_value_sightings(
    session: Session, drift_ids: Collection[uuid.UUID], *where: ColumnElement[bool]
) -> dict[uuid.UUID, list[ValueSighting]]:
    """Map each owned value drift id to its scans' sightings, the latest first."""
    sightings: dict[uuid.UUID, list[ValueSighting]] = defaultdict(list)
    for batch in chunked(list(dict.fromkeys(drift_ids))):
        for drift_id, scan_id, last_seen_at, values in session.execute(
            select(
                VariableValueDriftScan.variable_value_drift_id,
                VariableValueDriftScan.scan_config_id,
                VariableValueDriftScan.last_seen_at,
                VariableValueDriftScan.observed_values,
            )
            .where(VariableValueDriftScan.variable_value_drift_id.in_(batch), *where)
            .order_by(
                VariableValueDriftScan.last_seen_at.desc(), VariableValueDriftScan.scan_config_id
            )
        ).all():
            sightings[drift_id].append(ValueSighting(scan_id, last_seen_at, list(values or [])))
    return dict(sightings)


def lapsed_drift_owners(
    session: Session,
    owners: Mapping[uuid.UUID, Mapping[uuid.UUID, datetime]],
    now: datetime,
    *,
    min_lapse: timedelta,
    lapse_intervals: int,
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    """Return ``(drift_id, scan_id)`` ownerships whose scan no longer watches the drift.

    A scan that lost its schedule, or that has not seen the drift for ``min_lapse``
    (or ``lapse_intervals`` of its own intervals if longer), never releases ownership
    on its own and must not keep a cleared drift open.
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
        return now - to_utc(last_seen_at) > max(min_lapse, spec.delta * lapse_intervals)

    return {
        (drift_id, scan_id)
        for drift_id, seen in owners.items()
        for scan_id, last_seen_at in seen.items()
        if lapsed(scan_id, last_seen_at)
    }


def has_owner_clause(
    table: DriftScanTable[Any, Any],
    drift_id_column: InstrumentedAttribute[uuid.UUID],
    *where: ColumnElement[bool],
) -> ColumnElement[bool]:
    """SQL EXISTS predicate matching rows with an owning scan that satisfies ``where``."""
    return exists(select(1).where(table.drift_id_column == drift_id_column, *where))


def merge_observed_values(*lists: Iterable[str]) -> list[str]:
    """Every value once, in the order first met."""
    return list(dict.fromkeys(value for values in lists for value in values))


def joined_values(sightings: Iterable[ValueSighting], cutoff: datetime) -> list[str]:
    """The values of the scans that saw some since ``cutoff``."""
    return merge_observed_values(
        *(
            sighting.observed_values
            for sighting in sightings
            if to_utc(sighting.last_seen_at) >= cutoff
        )
    )


def rest_drift_on(
    session: Session, drift_id: uuid.UUID, sightings: Sequence[ValueSighting]
) -> None:
    """Rebuild a value drift row from the ``sightings`` left to it, the latest first.

    The row ages from their last sighting; with none in the retention window it keeps
    what the latest one saw.
    """
    session.execute(
        update(VariableValueDrift)
        .where(VariableValueDrift.id == drift_id)
        .values(
            observed_values=joined_values(sightings, retention_cutoff())
            or sightings[0].observed_values,
            detected_at=sightings[0].last_seen_at,
        )
        .execution_options(synchronize_session=False)
    )


def drop_scans_values(session: Session, scan_config_ids: Collection[uuid.UUID]) -> None:
    """Take what ``scan_config_ids`` saw out of the value drifts other scans still own.

    Call before deleting those scans. An accepted row keeps its accepted set.
    """
    doomed = list(dict.fromkeys(scan_config_ids))
    drift_ids = session.scalars(
        select(VariableValueDrift.id).where(
            VariableValueDrift.id.in_(
                select(VariableValueDriftScan.variable_value_drift_id).where(
                    VariableValueDriftScan.scan_config_id.in_(doomed)
                )
            ),
            VariableValueDrift.status != SCHEMA_DRIFT_STATUS_ACCEPTED,
        )
    ).all()
    kept = VariableValueDriftScan.scan_config_id.not_in(doomed)
    for drift_id, sightings in load_value_sightings(session, drift_ids, kept).items():
        rest_drift_on(session, drift_id, sightings)


def absorb_drift_scans[ScanT: _ScanRow](
    winner: _OwnedDrift[ScanT],
    loser: _OwnedDrift[ScanT],
    table: DriftScanTable[Any, ScanT],
) -> None:
    """Fold ``loser``'s scan ownership onto ``winner`` before deleting ``loser``.

    A value drift's ownership brings the values its scan saw.
    """
    winner_scans = {scan.scan_config_id: scan for scan in winner.scans}
    for scan in list(loser.scans):
        existing = winner_scans.get(scan.scan_config_id)
        if existing is not None:
            if to_utc(scan.last_seen_at) > to_utc(existing.last_seen_at):
                existing.last_seen_at = scan.last_seen_at
            if isinstance(existing, VariableValueDriftScan) and isinstance(
                scan, VariableValueDriftScan
            ):
                existing.observed_values = merge_observed_values(
                    existing.observed_values, scan.observed_values
                )
        else:
            evidence = (
                {"observed_values": list(scan.observed_values)}
                if isinstance(scan, VariableValueDriftScan)
                else {}
            )
            winner.scans.append(
                table.scan_model(
                    **{
                        table.drift_id_attr: winner.id,
                        "scan_config_id": scan.scan_config_id,
                        "last_seen_at": scan.last_seen_at,
                        **evidence,
                    }
                )
            )


def delete_orphaned_drifts_stmt(
    table: DriftScanTable[Any, Any], scan_config_ids: Collection[uuid.UUID]
) -> Delete:
    """Build a DELETE for untriaged open drifts whose only owners are ``scan_config_ids``."""
    doomed = list(dict.fromkeys(scan_config_ids))
    other = aliased(table.scan_model)
    other_drift_id = getattr(other, table.drift_id_attr)
    orphaned_ids = select(table.drift_id_column).where(
        table.scan_config_id_column.in_(doomed),
        ~select(literal(1))
        .where(
            other_drift_id == table.drift_id_column,
            other.scan_config_id.not_in(doomed),
        )
        .exists(),
    )
    drift_model: Any = table.drift_model
    return (
        delete(drift_model)
        .where(
            drift_model.id.in_(orphaned_ids),
            drift_model.status == SCHEMA_DRIFT_STATUS_OPEN,
            drift_model.resolution_note.is_(None),
        )
        .execution_options(synchronize_session=False)
    )
