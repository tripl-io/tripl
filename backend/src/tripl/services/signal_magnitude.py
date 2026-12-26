"""How big a signal is, and whether it clears the shared "Significant" gate."""

from __future__ import annotations

# Magnitude gate shared with the AnomaliesPage default "Significant" filter
# (frontend AnomaliesPage.MAGNITUDE_PRESETS -> minRelEffect 0.5). The sidebar /
# Overview badge (``monitoring_signal_count``) counts a signal only when its
# relative effect clears this bar, so the badge equals the page's default
# (significant) open-signal count across every scope.
SIGNIFICANT_MIN_REL_EFFECT = 0.5

# The magnitude a move off a zero baseline is reported as, and the ceiling every
# other magnitude is clamped to. It has to be FINITE: this number is shipped on
# ``MetricSignalResponse.relative_effect``, and Pydantic serializes ``inf`` to
# JSON null, so an unbounded value reached the client as "not computed" and the
# client re-derived a count-shaped estimate that lands below the gate. The badge,
# which gates in-process where ``inf`` still compares, counted such a signal while
# every page it links to hid it. Far above the highest magnitude
# preset ("Major", 1.0) so it cannot be mistaken for a measured ratio.
MAX_RELATIVE_EFFECT = 1e6


def relative_effect(actual: float, expected: float, *, count_shaped: bool = True) -> float:
    """How big a signal is, relative to what was expected.

    For a COUNT the denominator is floored at 1: dividing by a sub-unit
    expectation would let a scope with essentially no traffic outrank a real
    move on a busy one, which is why the floor is there and why it stays.

    A fractional series is not a count, and the floor is a category error on it.
    A conversion ratio expected at 0.12 and observed at 0.04 is a two-thirds
    collapse; divided by 1 it scores 0.08 and never clears the 0.5 gate, so the
    metric anomalies the detector deliberately admits (``detect.py`` drops the
    zero-fill and min-expected gates for fractional metrics) were invisible at
    the default magnitude level. Shape is decided the one way the
    codebase already decides it, ``core.metrics.value_kind.is_count_shaped``.

    Measured when this was written: of 191 open signals on production, all were
    event scope and none were affected — the fault was latent, waiting for the
    first percent-unit metric to move.

    Every branch is clamped to ``MAX_RELATIVE_EFFECT`` because the result travels
    over JSON, where a non-finite float becomes null (see that constant).
    """
    if count_shaped:
        return min(abs(actual - expected) / max(expected, 1.0), MAX_RELATIVE_EFFECT)
    if expected == 0:
        # No baseline to be relative to. Anything non-zero is unbounded change;
        # nothing from nothing is no change.
        return MAX_RELATIVE_EFFECT if actual != 0 else 0.0
    # A near-zero (but non-zero) fractional baseline overflows to inf on its own.
    return min(abs(actual - expected) / abs(expected), MAX_RELATIVE_EFFECT)


def is_significant_signal(actual: float, expected: float, *, count_shaped: bool = True) -> bool:
    """Whether a signal clears the shared "Significant" magnitude threshold."""
    return (
        relative_effect(actual, expected, count_shaped=count_shaped) >= SIGNIFICANT_MIN_REL_EFFECT
    )
