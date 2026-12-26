"""Constants shared across demo builders and the demo pipeline."""

from __future__ import annotations

#: The catalog metric the planned promo and the metric breakdown are about.
REVENUE_METRIC_NAME = "revenue_completed"

# The single branch-side edit (the pending change). Keyed by event name so the
# diff reports exactly one changed event; the copy matches the branch's story —
# the paywall CTA copy moves from "Buy now" to "Start free trial".
CHANGED_EVENT_NAME = "Buy Button Click"
