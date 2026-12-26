"""When each alert in a message happened, and what one window's alerts say together.

Pure functions over delivered items: no database and no message markup. The
digest renderer (``services.alerting.alerting_rendering``) writes each line's time and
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
from datetime import date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from tripl.alert_templates import has_baseline, scope_has_direction
from tripl.core.alert_schedule import resolve_timezone
from tripl.core.bucketing import to_utc
from tripl.core.intervals import INTERVALS, IntervalUnit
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
# Late data lands within hours. A spike more than this long after the drop is
# not that drop's missing events arriving, whatever its size.
CATCH_UP_MAX_GAP = timedelta(hours=12)
# Below this many missing events the ratio test means nothing: at night a scope
# that expects 3 and gets 0, then 8 against 4 a day later, passes it by chance.
CATCH_UP_MIN_SHORTFALL = 10.0
# "Many unrelated scopes spiked together": at least this many distinct scopes OF
# ONE KIND spiked in one bucket. One kind, because the kinds nest: a surge in one
# event also lifts its event type and the project total, and those three are
# one surge, not three scopes agreeing.
SHARED_SPIKE_MIN_SCOPES = 3
# ...each by at least this share of its expectation. A scope a little above its
# baseline is the everyday noise that co-fires with anything.
SHARED_SPIKE_MIN_RISE = 0.5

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


def item_moments(item: AlertDeliveryItem) -> list[datetime]:
    """Every bucket a line names: its own, and its run's ends when it has a span.

    What the window line and the "carry a date" decision are computed over, so
    a run that started yesterday evening makes the message print dates even
    when every line's peak fell today.
    """
    start, end = item_span(item)
    return [to_utc(moment) for moment in (item.bucket, start, end) if moment is not None]


def item_span(item: AlertDeliveryItem) -> tuple[datetime | None, datetime | None]:
    """``(span_from, span_to)``, read so that a stand-in without them has none.

    Read through ``getattr`` because the renderers also take light stand-ins
    for items (tests, previews) that predate the span.
    """
    return getattr(item, "span_from", None), getattr(item, "span_to", None)


def item_first_bucket(item: AlertDeliveryItem) -> datetime:
    """The earliest bucket a line names: its run's start, or its peak if earlier.

    A digest line's ``bucket`` is its PEAK, which can sit after the run began
    (14:00-16:00 peaking at 15:00) or before it, in an earlier episode. Anything
    that asks when an incident started reads this, never ``bucket`` alone.
    """
    start, _ = item_span(item)
    bucket = to_utc(item.bucket)
    return bucket if start is None else min(bucket, to_utc(start))


def item_last_bucket(item: AlertDeliveryItem) -> datetime:
    """The newest bucket a line names: its run's end, or its peak if later.

    The bucket the incident was last seen at, which is the one the signals list
    shows as the scope's newest anomaly. ``bucket`` alone is the PEAK on a
    digest line and lags it by the rest of the run.
    """
    _, end = item_span(item)
    bucket = to_utc(item.bucket)
    return bucket if end is None else max(bucket, to_utc(end))


def item_covers_bucket(
    bucket: datetime,
    span_from: datetime | None,
    span_to: datetime | None,
    wanted: datetime,
) -> bool:
    """Does a line with this peak ``bucket`` and span speak for ``wanted``?

    Its peak, or any bucket of its latest run. Taken as columns rather than an
    item so a query that selected only those can ask it. Every value is
    normalised to UTC, since SQLite hands back naive datetimes.
    """
    target = to_utc(wanted)
    if to_utc(bucket) == target:
        return True
    if span_from is None or span_to is None:
        return False
    return to_utc(span_from) <= target <= to_utc(span_to)


def duration_label(length: timedelta, unit: IntervalUnit) -> str:
    """ "3h", "45m", "2d", "3w": a run's length in its own interval's unit.

    Minutes become hours once they make whole hours, so four 15-minute buckets
    read "1h" rather than "60m".
    """
    minutes = int(length.total_seconds() // 60)
    if unit is IntervalUnit.week:
        return f"{minutes // (7 * 24 * 60)}w"
    if unit is IntervalUnit.day:
        return f"{minutes // (24 * 60)}d"
    if unit is IntervalUnit.hour or minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def _offset_label(offset: timedelta | None) -> str:
    """ "UTC+2", "UTC+5:30", "UTC-3"."""
    minutes = int((offset or timedelta()).total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours}" + (f":{rest:02d}" if rest else "")


def _wall_time(local: datetime) -> str:
    """``local`` as "02:00", or "02:00 UTC+2" when the zone shows that time twice.

    On the night the clocks go back one wall-clock hour happens twice, and two
    buckets an hour apart would print the same label: "dropped at 02:00,
    spiked at 02:00". The offset is the only thing that tells them apart.
    """
    text = f"{local:%H:%M}"
    if local.replace(fold=1 - local.fold).utcoffset() != local.utcoffset():
        text += f" {_offset_label(local.utcoffset())}"
    return text


@dataclass(frozen=True)
class BucketClock:
    """How one message writes its items' bucket times.

    Built once per message from the items its header describes, so every line,
    the window line and every part of a split digest use the same style.
    """

    zone: ZoneInfo
    with_date: bool
    date_only_items: frozenset[uuid.UUID] = frozenset()

    def label(self, bucket: datetime, *, date_only: bool = False) -> str:
        """ "03:00", "Nov 26 03:00" across several days, or "Nov 26" for a daily bucket."""
        moment = to_utc(bucket)
        if date_only:
            return f"{moment:%b %d}"
        local = moment.astimezone(self.zone)
        return f"{local:%b %d} {_wall_time(local)}" if self.with_date else _wall_time(local)

    def span_label(self, bucket: datetime | None, interval: str | None) -> str:
        """The bucket as a clause for a sentence: "between 14:00 and 15:00".

        "on Nov 26" for a daily bucket, "in the week of Nov 24" for a weekly
        one, and "at 14:00" when the interval is not known (the rule
        simulator replays a bucket without one). Empty without a bucket.
        """
        if bucket is None:
            return ""
        if interval == ScanInterval.w1.value:
            return f"in the week of {self.label(bucket, date_only=True)}"
        if interval in DATE_ONLY_INTERVALS:
            return f"on {self.label(bucket, date_only=True)}"
        start = self.label(bucket)
        spec = INTERVALS.get(interval or "")
        if spec is None:
            return f"at {start}"
        end = to_utc(bucket) + spec.delta
        end_local = end.astimezone(self.zone)
        same_day = self._local_day(bucket) == end_local.date()
        end_text = _wall_time(end_local) if same_day or not self.with_date else self.label(end)
        return f"between {start} and {end_text}"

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
            return _wall_time(to_utc(item.bucket).astimezone(self.zone))
        return self.label(item.bucket, date_only=date_only)

    def run_label(self, item: AlertDeliveryItem, interval: str | None) -> str:
        """The incident's latest run: "14:00–16:00 (3h)", or one bucket's label.

        A digest line used to name only its latest bucket, so a three-hour spike
        read as one hour. The run is ``span_from``..``span_to`` (both bucket
        starts, as every other label here), written in this clock: a date on
        each end when the message carries dates and the ends fall on different
        days, the UTC dates alone for a daily or weekly bucket. The duration in
        brackets counts the last bucket whole, and is left out when the
        interval is not known.

        A run of one bucket is that bucket's label — for a one-hour incident,
        exactly ``item_label`` — and so is an item without a span (every
        immediate delivery, and digests minted before spans were recorded).
        """
        if item.bucket is None:
            return ""
        start, end = item_span(item)
        if start is None or end is None:
            return self.item_label(item)
        date_only = item.id in self.date_only_items
        if to_utc(start) == to_utc(end):
            if to_utc(end) == to_utc(item.bucket):
                return self.item_label(item)
            return self.label(end, date_only=date_only)
        first = self.label(start, date_only=date_only)
        if not date_only and self.with_date and self._local_day(start) == self._local_day(end):
            last = _wall_time(to_utc(end).astimezone(self.zone))
        else:
            last = self.label(end, date_only=date_only)
        text = f"{first}–{last}"
        spec = INTERVALS.get(interval or "")
        if spec is not None:
            text += f" ({duration_label(to_utc(end) - to_utc(start) + spec.delta, spec.unit)})"
        return text

    def peak_label(self, item: AlertDeliveryItem) -> str:
        """ ", peak 15:00" when the line covers more than one bucket; "" otherwise.

        A line's numbers are its peak bucket's (``alert_flush._rehydrate``), so
        a reader of "14:00–16:00 (3h) … 581 vs 110" has to be told which hour
        581 was. The date is left out when the run's last bucket already names
        the same day. Empty for a single-bucket line, an item without a span and
        a drift, which has no peak.
        """
        start, end = item_span(item)
        if (
            item.bucket is None
            or start is None
            or end is None
            or not scope_has_direction(item.scope_type)
        ):
            return ""
        peak = to_utc(item.bucket)
        if to_utc(start) == peak and to_utc(end) == peak:
            return ""
        if (
            self.with_date
            and item.id not in self.date_only_items
            and self._local_day(end) == self._local_day(peak)
        ):
            return f", peak {_wall_time(peak.astimezone(self.zone))}"
        return f", peak {self.item_label(item)}"

    def window_label(self, items: Iterable[AlertDeliveryItem]) -> str:
        """The period ``items`` cover, written the way their lines are.

        The lines with a time of day set it, in the project's zone, and carry a
        date exactly when it does. A digest of daily buckets alone names their
        UTC dates, the dates its lines show: the same midnight converted to a
        zone west of Greenwich would put the window on the day before.
        """
        timed: list[datetime] = []
        dated: list[datetime] = []
        for item in items:
            (dated if item.id in self.date_only_items else timed).extend(item_moments(item))
        if timed:
            start = min(timed).astimezone(self.zone)
            end = max(timed).astimezone(self.zone)
            if not self.with_date:
                return f"{start:%b %d}, {_wall_time(start)}–{_wall_time(end)} {self.zone.key}"
            return (
                f"{start:%b %d} {_wall_time(start)} – {end:%b %d} {_wall_time(end)} {self.zone.key}"
            )
        if not dated:
            return ""
        first, last = min(dated), max(dated)
        if first.date() == last.date():
            return f"{first:%b %d} UTC"
        return f"{first:%b %d} – {last:%b %d} UTC"

    def _local_day(self, bucket: datetime) -> date:
        return to_utc(bucket).astimezone(self.zone).date()


def bucket_clock(
    items: Sequence[AlertDeliveryItem],
    timezone_name: str | None,
    bucket_intervals: Mapping[uuid.UUID, str | None] | None = None,
) -> BucketClock:
    """The clock for a message describing ``items`` in the project's zone.

    ``bucket_intervals`` maps an item id to the interval its bucket was
    collected at; an item it does not name gets a time of day. Whether the times
    carry a date is decided by the items that show a time: a daily bucket's
    midnight is not a moment, and in a zone west of Greenwich it would add a
    calendar day that no line shows.
    """
    zone = resolve_timezone(timezone_name)
    intervals = bucket_intervals or {}
    date_only_items = frozenset(
        item.id for item in items if intervals.get(item.id) in DATE_ONLY_INTERVALS
    )
    return BucketClock(
        zone=zone,
        with_date=spans_several_days(
            (
                moment
                for item in items
                if item.id not in date_only_items
                for moment in item_moments(item)
            ),
            zone,
        ),
        date_only_items=date_only_items,
    )


def is_recurring(item: AlertDeliveryItem) -> bool:
    """Was this item's incident delivered before it was minted?

    Read from the history the item snapshotted (``group_prior_deliveries``),
    so a row written before that column existed is never called recurring.
    """
    return (item.group_prior_deliveries or 0) > 0


def _short_date(moment: datetime, zone: tzinfo, *, reference: datetime | None) -> str:
    """ "Aug 8", or "Aug 8 2025" when the year is not the reference's."""
    local = to_utc(moment).astimezone(zone)
    text = f"{local:%b} {local.day}"
    if reference is not None and to_utc(reference).astimezone(zone).year != local.year:
        text += f" {local.year}"
    return text


def recurrence_text(item: AlertDeliveryItem, zone: tzinfo) -> str:
    """ "recurring: 34 deliveries since Aug 8", or "" for a first delivery.

    The count is the earlier sent deliveries of the same incident, every
    destination counted, as of when this item was minted. The date is the first
    of them in ``zone``, with the year only when it differs from the bucket's.
    """
    if not is_recurring(item):
        return ""
    count = item.group_prior_deliveries or 0
    text = f"recurring: {count} {'delivery' if count == 1 else 'deliveries'}"
    if item.group_first_delivered_at is not None:
        text += f" since {_short_date(item.group_first_delivered_at, zone, reference=item.bucket)}"
    return text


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
    """Every drop-to-near-zero followed, in the same scope, by a similar spike.

    The spike is the scope's next one, within :data:`CATCH_UP_MAX_GAP` of the
    drop, and the drop must have missed at least :data:`CATCH_UP_MIN_SHORTFALL`.
    """
    found: list[CatchUp] = []
    for group in reversing_scopes(item for item in items if is_volume(item)).values():
        used: set[uuid.UUID] = set()
        for index, drop in enumerate(group):
            if (
                drop.direction != AnomalyDirection.drop.value
                or not _near_zero(drop)
                or drop.expected_count - drop.actual_count < CATCH_UP_MIN_SHORTFALL
            ):
                continue
            for spike in group[index + 1 :]:
                if (
                    spike.id in used
                    or spike.direction != AnomalyDirection.spike.value
                    or not has_baseline(spike.expected_count)
                    or _by_time(spike) <= _by_time(drop)
                ):
                    continue
                if _by_time(spike) - _by_time(drop) > CATCH_UP_MAX_GAP:
                    break
                pair = CatchUp(drop=drop, spike=spike)
                if CATCH_UP_RATIO_MIN <= pair.excess / pair.shortfall <= CATCH_UP_RATIO_MAX:
                    found.append(pair)
                    used.add(spike.id)
                break
    return sorted(found, key=lambda pair: _by_time(pair.drop))


@dataclass(frozen=True)
class SharedSpike:
    """One bucket in which many different scopes of one kind spiked together.

    ``after_gap``: some volume scope fell to near zero in an earlier bucket not
    more than :data:`CATCH_UP_MAX_GAP` before. That is what makes a shared spike
    look like late data landing at once; without it, a campaign or a seasonal
    peak has the same shape.
    """

    bucket: datetime
    scope_type: str
    items: tuple[AlertDeliveryItem, ...]
    after_gap: bool = False


def _rose_enough(item: AlertDeliveryItem) -> bool:
    return (
        has_baseline(item.expected_count)
        and item.expected_count > 0
        and item.actual_count - item.expected_count >= item.expected_count * SHARED_SPIKE_MIN_RISE
    )


def find_shared_spikes(
    items: Iterable[AlertDeliveryItem], *, min_scopes: int = SHARED_SPIKE_MIN_SCOPES
) -> list[SharedSpike]:
    """Buckets where at least ``min_scopes`` distinct volume scopes of one kind spiked.

    Counted per kind (events with events, event types with event types,
    metrics with metrics) because the kinds nest, and only spikes of at least
    :data:`SHARED_SPIKE_MIN_RISE` count. The project total is one scope, so it
    never makes a group.
    """
    materialised = [item for item in items if is_volume(item) and item.bucket is not None]
    gap_times = [
        _by_time(item)
        for item in materialised
        if item.direction == AnomalyDirection.drop.value and _near_zero(item)
    ]
    by_bucket: dict[tuple[datetime, str], dict[ScopeKey, AlertDeliveryItem]] = {}
    for item in materialised:
        if item.direction == AnomalyDirection.spike.value and _rose_enough(item):
            by_bucket.setdefault((_by_time(item), item.scope_type), {}).setdefault(
                scope_key(item), item
            )
    return [
        SharedSpike(
            bucket=bucket,
            scope_type=scope_type,
            items=tuple(sorted(scopes.values(), key=lambda item: item.scope_name)),
            after_gap=any(timedelta() < bucket - gap <= CATCH_UP_MAX_GAP for gap in gap_times),
        )
        for (bucket, scope_type), scopes in sorted(by_bucket.items())
        if len(scopes) >= min_scopes
    ]
