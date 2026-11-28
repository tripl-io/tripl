"""When each alert in a message happened, and what one window's alerts say together.

Pure functions over delivered items: no database and no message markup. The
digest renderer (``worker.tasks.alerts_messages``) writes each line's time and
the per-scope timeline from them, and the AI note's prompt quotes the two
window-level patterns found here, so the note and the lines under it are built
from the same facts.

Why a digest needs this at all: a digest is decoupled from its data by up to a
day, and one scope can fire more than once inside the window. A production
digest listed ``custom_price_middle_choose`` under "down" (0 vs 520.8) and under
"up" (581 vs 110.4) with no time on either line, so the reader saw a
contradiction and could not tell which came first. The AI note, which had only
the numbers, guessed a release; the actual shape — a drop to zero, then a spike
of the same size an hour later, alongside a dozen unrelated scopes spiking in
that same hour — is what late-arriving data looks like.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo

from tripl.alert_templates import has_baseline, scope_has_direction
from tripl.core.alert_schedule import resolve_timezone
from tripl.core.bucketing import to_utc
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.domain_enums import AnomalyDirection, MetricScopeType, ScanInterval

# A bucket this wide is a whole UTC calendar day (or a Monday-anchored week), so
# its time of day says nothing and the label is the date alone. The date is the
# bucket's UTC date: converting midnight UTC into a zone west of Greenwich would
# name the day before the one the bucket counts.
DATE_ONLY_INTERVALS = frozenset({ScanInterval.d1.value, ScanInterval.w1.value})

# The scopes whose numbers are event volumes. The window-level patterns below
# are about data arriving late, which only a volume can show; a release
# regression or a freshness item moves for other reasons.
_VOLUME_SCOPES = frozenset(
    {
        MetricScopeType.project_total.value,
        MetricScopeType.event_type.value,
        MetricScopeType.event.value,
        MetricScopeType.metric.value,
    }
)

# "Dropped to near zero": at most this share of the expected volume arrived.
NEAR_ZERO_SHARE = 0.1
# "Spiked by a similar amount": the excess of the later spike over its own
# expectation is within this factor of what the drop was missing. Wider than
# this and the spike is something else — several hours of missing data, or a
# real surge — and the prompt must not call it a catch-up.
CATCH_UP_RATIO_MIN = 0.5
CATCH_UP_RATIO_MAX = 2.0
# "Many unrelated scopes spiked together": at least this many distinct scopes
# spiked in one bucket.
SHARED_SPIKE_MIN_SCOPES = 3

ScopeKey = tuple[str, str]


def scope_key(item: AlertDeliveryItem) -> ScopeKey:
    """One scope, whatever its display name: the pair the incidents are keyed by."""
    return item.scope_type, item.scope_ref


def spans_several_days(buckets: Iterable[datetime], zone: tzinfo) -> bool:
    """Do these buckets fall on more than one calendar day in ``zone``?

    The same test the digest's window line makes, so a line's time carries a
    date exactly when the window above it does.
    """
    return len({to_utc(bucket).astimezone(zone).date() for bucket in buckets}) > 1


@dataclass(frozen=True)
class BucketClock:
    """How one message writes its items' bucket times.

    Built once per message from the items its header describes, so every line
    and every part of a split digest uses the same style.
    """

    zone: tzinfo
    with_date: bool
    date_only_items: frozenset[uuid.UUID] = frozenset()

    def label(self, bucket: datetime, *, date_only: bool = False) -> str:
        """ "03:00", "Nov 26 03:00" across several days, or "Nov 26" for a daily bucket."""
        moment = to_utc(bucket)
        if date_only:
            return f"{moment:%b %d}"
        local = moment.astimezone(self.zone)
        return f"{local:%b %d %H:%M}" if self.with_date else f"{local:%H:%M}"

    def item_label(self, item: AlertDeliveryItem, *, after: AlertDeliveryItem | None = None) -> str:
        """``item``'s label; with ``after``, the date is left out when it repeats.

        For a run of times read left to right — "dropped at Nov 26 13:00,
        spiked at 14:00" — where the second date only restates the first.
        """
        if item.bucket is None:
            return ""
        date_only = item.id in self.date_only_items
        if (
            after is not None
            and after.bucket is not None
            and self.with_date
            and not date_only
            and after.id not in self.date_only_items
            and self._local_day(after.bucket) == self._local_day(item.bucket)
        ):
            return f"{to_utc(item.bucket).astimezone(self.zone):%H:%M}"
        return self.label(item.bucket, date_only=date_only)

    def _local_day(self, bucket: datetime) -> date:
        return to_utc(bucket).astimezone(self.zone).date()


def bucket_clock(
    items: Sequence[AlertDeliveryItem],
    timezone_name: str | None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> BucketClock:
    """The clock for a message describing ``items`` in the project's zone.

    ``bucket_intervals`` maps an item id to the interval its bucket was
    collected at; an item it does not name gets a time of day.
    """
    zone = resolve_timezone(timezone_name)
    intervals = bucket_intervals or {}
    return BucketClock(
        zone=zone,
        with_date=spans_several_days(
            (item.bucket for item in items if item.bucket is not None), zone
        ),
        date_only_items=frozenset(
            item.id for item in items if intervals.get(item.id) in DATE_ONLY_INTERVALS
        ),
    )


def _by_time(item: AlertDeliveryItem) -> datetime:
    return to_utc(item.bucket)


def reversing_scopes(items: Iterable[AlertDeliveryItem]) -> dict[ScopeKey, list[AlertDeliveryItem]]:
    """Scopes that both dropped and spiked in this window, incidents oldest first.

    These are the scopes a digest lists under two headings. Repeat incidents in
    one direction need no cross-reference: they sit next to each other in their
    group, each with its own time.
    """
    by_scope: dict[ScopeKey, list[AlertDeliveryItem]] = {}
    for item in items:
        if scope_has_direction(item.scope_type):
            by_scope.setdefault(scope_key(item), []).append(item)
    return {
        key: sorted(group, key=_by_time)
        for key, group in by_scope.items()
        if {item.direction == AnomalyDirection.spike.value for item in group} == {True, False}
    }


def is_volume(item: AlertDeliveryItem) -> bool:
    return item.scope_type in _VOLUME_SCOPES


@dataclass(frozen=True)
class CatchUp:
    """A scope that fell to near zero, then spiked by about what it had missed.

    The shape of data that arrived late: the missing events land in a later
    bucket on top of that bucket's own. It is a possibility, not a finding —
    the prompt says so in those words.
    """

    drop: AlertDeliveryItem
    spike: AlertDeliveryItem

    @property
    def shortfall(self) -> float:
        return self.drop.expected_count - self.drop.actual_count

    @property
    def excess(self) -> float:
        return self.spike.actual_count - self.spike.expected_count


def _near_zero(item: AlertDeliveryItem) -> bool:
    # A positive baseline only: a signed catalog metric at -100 has no "zero"
    # to fall towards in this sense.
    return item.expected_count > 0 and item.actual_count <= item.expected_count * NEAR_ZERO_SHARE


def find_catch_ups(items: Iterable[AlertDeliveryItem]) -> list[CatchUp]:
    """Every drop-to-near-zero followed, in the same scope, by a similar spike."""
    found: list[CatchUp] = []
    for group in reversing_scopes(item for item in items if is_volume(item)).values():
        used: set[uuid.UUID] = set()
        for index, drop in enumerate(group):
            if drop.direction != AnomalyDirection.drop.value or not _near_zero(drop):
                continue
            for spike in group[index + 1 :]:
                if (
                    spike.id in used
                    or spike.direction != AnomalyDirection.spike.value
                    or not has_baseline(spike.expected_count)
                    or _by_time(spike) <= _by_time(drop)
                ):
                    continue
                pair = CatchUp(drop=drop, spike=spike)
                if CATCH_UP_RATIO_MIN <= pair.excess / pair.shortfall <= CATCH_UP_RATIO_MAX:
                    found.append(pair)
                    used.add(spike.id)
                break
    return sorted(found, key=lambda pair: _by_time(pair.drop))


@dataclass(frozen=True)
class SharedSpike:
    """One bucket in which many different scopes spiked together."""

    bucket: datetime
    items: tuple[AlertDeliveryItem, ...]


def find_shared_spikes(
    items: Iterable[AlertDeliveryItem], *, min_scopes: int = SHARED_SPIKE_MIN_SCOPES
) -> list[SharedSpike]:
    """Buckets where at least ``min_scopes`` distinct volume scopes spiked."""
    by_bucket: dict[datetime, dict[ScopeKey, AlertDeliveryItem]] = {}
    for item in items:
        if is_volume(item) and item.direction == AnomalyDirection.spike.value:
            by_bucket.setdefault(_by_time(item), {}).setdefault(scope_key(item), item)
    return [
        SharedSpike(
            bucket=bucket,
            items=tuple(sorted(scopes.values(), key=lambda item: item.scope_name)),
        )
        for bucket, scopes in sorted(by_bucket.items())
        if len(scopes) >= min_scopes
    ]
