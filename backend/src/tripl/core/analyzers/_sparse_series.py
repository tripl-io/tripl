"""Recognising a sparse, bursty count series from its own history.

Some events are emitted by a handful of devices at a time, each of which sends
a burst of rows within seconds (a slider that reports every value it passes
through, say). Bucketed by the hour, such a series is either empty or a burst of
hundreds, and which one an hour gets is close to a coin toss: it has nothing to
do with the hour of the day or of the week. The phase baseline cannot model
that. Its median of a few same-phase factors lands on a burst, so an ordinary
empty hour reads as "0 vs 520, down 100%" and an ordinary burst as a spike, every
day.

This module decides, from the history before the bucket being judged, whether a
series behaves like that, and what is ordinary for it:

* A series is SPARSE when it keeps coming up empty at phases that are normally
  busy, in the older half of its history and in the newer half alike, AND its
  non-empty buckets are themselves widely spread (a fair share of them sit under
  half of their phase's typical value). Empty stretches are counted as runs, not
  buckets, so one long outage in the past counts once, and a phase that is
  quiet every night or every weekend is not "normally busy" and does not count
  at all. The spread test keeps out a dense series that merely drops out for an
  hour now and then: its non-empty buckets all sit close to their phase's
  typical value, so a fall to half of it is still news there.
* A bucket below what the series usually sends when it sends anything at all
  (the low end of its past non-empty buckets) counts as EMPTY. A series that
  stops bursting and keeps sending a row or two an hour is as good as silent,
  and is judged by the same empty-run rule as one that sends nothing.
* For a sparse series, a run of empty buckets is ordinary while it is no longer
  (in normally-busy buckets) than the empty runs the series has had before, and
  a burst is ordinary while it is no larger than the bursts it has produced
  before. Both limits are a high percentile rather than the maximum, so one past
  incident cannot raise them on its own.

It is deliberately conservative. A dense series never qualifies, because its
non-empty buckets are not spread out like bursts; a series that only recently
started coming up empty (a real outage, or one that is still in its first few
buckets) does not qualify either, because the older half of its history has to
show the same behaviour.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil
from statistics import median

# Why a scored bucket outside its band was not flagged. Stored with the bucket's
# baseline and served with the series point, so the chart and the API can say
# why the bucket carries no signal.
SPARSE_LOW = "sparse_low"
USUAL_BURST = "usual_burst"

# A series is sparse when, in each half of its history, at least this share of
# its normally-busy buckets opened an empty run: on an hourly series with about
# twenty busy hours a day, an empty run every day and a half or so. A dense
# series is never empty at its busy phases, so it would need a separate outage
# that often, in both halves, to qualify. Simulated 0-or-burst series of a few
# devices an hour sit at 0.05-0.13; one averaging eight devices an hour, which
# is empty in 4% of its hours, sits right at this line.
_MIN_EMPTY_RUN_RATE = 0.03
# ...and when each half has at least this many such runs, so that two or three
# unlucky buckets in a short history do not make a series sparse.
_MIN_EMPTY_RUNS_PER_HALF = 3
# ...and when at least this share of its non-empty buckets at busy phases sit
# under ``_LOW_RATIO`` of their phase's typical value. Simulated 0-or-burst
# series sit at 0.12-0.19; a dense series, even one that drops out for an hour
# every day, sits at 0.00, because its non-empty values stay within a few
# percent of the phase's typical value.
_MIN_LOW_SHARE = 0.08
_LOW_RATIO = 0.5
# A bucket under this percentile of the series' past non-empty buckets at busy
# phases counts as empty: on the simulated bursty series, a bucket of under
# 30-50 rows where a single device's burst is usually around 85.
_NEAR_EMPTY_PERCENTILE = 0.05
# Percentile of the past empty-run lengths and burst sizes that still counts as
# "usual". Below 1.0 so that a single past incident (a real outage, a one-off
# flood of rows) does not widen what is ordinary for the weeks it stays in the
# history.
_USUAL_PERCENTILE = 0.99


@dataclass(frozen=True)
class SparseProfile:
    """What is ordinary for a series that the history says is sparse.

    ``busy_phases`` are the phases (positions in ``period``) whose typical value
    reaches the busy floor. A bucket below ``near_empty_below`` counts as empty.
    ``longest_usual_empty_run`` counts busy buckets only: an empty night is not
    part of how long the series was unexpectedly empty.
    """

    period: int
    busy_phases: frozenset[int]
    near_empty_below: float
    longest_usual_empty_run: int
    largest_usual_burst: float

    def is_empty(self, count: float) -> bool:
        """Whether ``count`` is no more than this series sends when it is idle."""
        return count < self.near_empty_below

    def busy_buckets(self, slots: Sequence[int], start: int, end: int) -> int:
        """How many of the buckets in ``[start, end)`` sit at a busy phase."""
        return sum(1 for j in range(start, end) if slots[j] % self.period in self.busy_phases)


def _nearest_rank(sorted_values: Sequence[float], percentile: float) -> float:
    return sorted_values[max(ceil(percentile * len(sorted_values)) - 1, 0)]


def _empty_runs(
    counts: Sequence[float],
    slots: Sequence[int],
    cut: int,
    period: int,
    busy: frozenset[int],
    near_empty_below: float,
) -> list[tuple[int, int]]:
    """Runs of empty buckets (below ``near_empty_below``) before ``cut`` that reach a busy phase.

    Each run is ``(index of its first busy bucket, number of busy buckets)``.
    Runs are contiguous in the analysed series, as in the outage collapse: a
    bucket the scan never covered is absent and does not split a run.
    """
    runs: list[tuple[int, int]] = []
    index = 0
    while index < cut:
        if counts[index] >= near_empty_below:
            index += 1
            continue
        first_busy: int | None = None
        busy_length = 0
        while index < cut and counts[index] < near_empty_below:
            if slots[index] % period in busy:
                busy_length += 1
                if first_busy is None:
                    first_busy = index
            index += 1
        if first_busy is not None:
            runs.append((first_busy, busy_length))
    return runs


def sparse_profile(
    counts: Sequence[float],
    slots: Sequence[int],
    *,
    cut: int,
    period: int,
    busy_floor: float,
) -> SparseProfile | None:
    """The sparse profile of ``counts[:cut]``, or ``None`` when it is not sparse.

    ``period`` is the phase period the detector itself uses at ``cut`` and
    ``busy_floor`` the volume a phase's median must reach to count as normally
    busy (the detector's ``min_expected_count``, at least 1).
    """
    if cut <= 0:
        return None
    values_by_phase: dict[int, list[float]] = {}
    for j in range(cut):
        values_by_phase.setdefault(slots[j] % period, []).append(counts[j])
    typical = {phase: median(values) for phase, values in values_by_phase.items()}
    busy = frozenset(phase for phase, value in typical.items() if value >= busy_floor)
    if not busy:
        return None

    # Non-empty buckets at busy phases, as (count, count / phase's typical value).
    sent = [
        (counts[j], counts[j] / typical[slots[j] % period])
        for j in range(cut)
        if counts[j] > 0 and slots[j] % period in busy
    ]
    if not sent:
        return None
    low_share = sum(1 for _count, ratio in sent if ratio < _LOW_RATIO) / len(sent)
    if low_share < _MIN_LOW_SHARE:
        return None
    near_empty_below = _nearest_rank(
        sorted(count for count, _ratio in sent), _NEAR_EMPTY_PERCENTILE
    )

    runs = _empty_runs(counts, slots, cut, period, busy, near_empty_below)
    middle = cut // 2
    for low, high in ((0, middle), (middle, cut)):
        busy_buckets = sum(1 for j in range(low, high) if slots[j] % period in busy)
        runs_here = sum(1 for first, _length in runs if low <= first < high)
        if (
            busy_buckets == 0
            or runs_here < _MIN_EMPTY_RUNS_PER_HALF
            or runs_here / busy_buckets < _MIN_EMPTY_RUN_RATE
        ):
            return None

    bursts = sorted(count for count in counts[:cut] if count > 0)
    if not bursts:
        return None
    return SparseProfile(
        period=period,
        busy_phases=busy,
        near_empty_below=near_empty_below,
        longest_usual_empty_run=int(
            _nearest_rank(sorted(length for _first, length in runs), _USUAL_PERCENTILE)
        ),
        largest_usual_burst=_nearest_rank(bursts, _USUAL_PERCENTILE),
    )
