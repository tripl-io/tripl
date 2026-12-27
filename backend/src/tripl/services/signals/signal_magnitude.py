"""How big a signal is, and whether it clears the shared "Significant" gate."""

from __future__ import annotations

# The "Significant" magnitude gate. Must equal ``SIGNIFICANT_MIN_REL_EFFECT`` in
# ``frontend/src/lib/signalMagnitude.ts``, the AnomaliesPage default filter. The
# sidebar and Overview badge count only signals clearing this bar, so badge and
# page match.
SIGNIFICANT_MIN_REL_EFFECT = 0.5

# Finite ceiling for zero-baseline and extreme relative effects. Must stay
# finite because Pydantic serializes ``inf`` as JSON ``null``, causing the UI to
# re-derive a lower count-shaped estimate and disagree with the badge. Far above
# the highest preset ("Major", 1.0).
MAX_RELATIVE_EFFECT = 1e6


def relative_effect(actual: float, expected: float, *, count_shaped: bool = True) -> float:
    """Compute relative signal magnitude, clamped to :data:`MAX_RELATIVE_EFFECT`.

    Count-shaped series floor the denominator at 1.0 so tiny traffic cannot
    outrank real moves. Fractional series (``core.metrics.value_kind.is_count_shaped``
    is False) must not use that floor: a ratio falling from 0.12 to 0.04 would score
    0.08 and miss the "Significant" gate.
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
