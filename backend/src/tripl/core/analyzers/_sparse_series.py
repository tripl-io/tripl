"""Identify sparse, bursty count series from prior history and bound normal idle runs/bursts.

A series is sparse only when:
- Both halves of its history open empty runs at normally-busy phases (runs, not
  buckets, so one past outage counts once, and quiet nights/weekends are excluded).
- Enough non-empty busy buckets fall below ``_LOW_RATIO`` of their phase median
  (excludes dense series with occasional dropouts).

Buckets below ``near_empty_below`` count as empty. Normal idle-run length and
burst size are the ``_USUAL_PERCENTILE`` of past values.
A dense series or a brand-new outage does not qualify.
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

# Minimum empty-run start rate per busy bucket in each half of history. Lowering
# risks classifying dense series with occasional dropouts as sparse; raising
# misses bursty series empty in ~4% of busy hours.
_MIN_EMPTY_RUN_RATE = 0.03
# Minimum empty runs in each half so a few unlucky buckets in short history do
# not mark a series sparse.
_MIN_EMPTY_RUNS_PER_HALF = 3
# Minimum share of non-empty busy buckets below ``_LOW_RATIO`` of phase median.
# Dense series with brief dropouts sit near 0; bursty series sit well above 0.08.
_MIN_LOW_SHARE = 0.08
_LOW_RATIO = 0.5
# Percentile of past non-empty busy buckets below which a bucket counts as empty
# (treats trickle traffic far below a single device burst as idle).
_NEAR_EMPTY_PERCENTILE = 0.05
# Percentile of past empty-run lengths and burst sizes that still counts as usual.
# From 100 values up it leaves out the largest, so one huge bucket does not raise
# the burst limit. With fewer values it is the maximum: one past outage then
# raises the usual empty-run length while it stays in the history.
_USUAL_PERCENTILE = 0.99


@dataclass(frozen=True)
class SparseProfile:
    """Normal bounds for a sparse series.

    ``busy_phases`` are phases whose median reaches the busy floor. Counts under
    ``near_empty_below`` count as empty. ``longest_usual_empty_run`` counts busy
    buckets only (excluding quiet nights).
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
    """Return runs of empty buckets (``< near_empty_below``) before ``cut`` hitting a busy phase.

    Each tuple is ``(first_busy_index, busy_bucket_count)``. Runs are contiguous
    in the analyzed series so uncovered absent buckets do not split a run.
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
    """Return the :class:`SparseProfile` of ``counts[:cut]``, or ``None`` if not sparse.

    ``period`` is the detector's phase period at ``cut`` and ``busy_floor`` is
    the median volume required for a phase to count as normally busy.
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
