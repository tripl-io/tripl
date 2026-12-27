"""Error sanitization for user-facing worker fields.

Raw driver and SQLAlchemy errors often include hostnames, ports, and library
internals that belong only in logs. :func:`user_facing_error` maps unknown
exceptions to safe summaries while passing curated, operator-actionable errors
(``CollectionError``, ``NameFormatError``, and ``WarehouseCapabilityError``)
through verbatim.
"""

from __future__ import annotations

from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.errors import CollectionError
from tripl.core.name_template import NameFormatError

# Security: these messages reach users verbatim. ``WarehouseCapabilityError`` is
# raised in the adapters next to driver text, so every raise site may interpolate
# only operator-supplied values, names (never values) of secret settings, a column
# type or a server version. A site that cannot promise that must wrap its error in
# ``CollectionError`` at the worker boundary; do not widen this tuple.
_CURATED_ERRORS = (CollectionError, NameFormatError, WarehouseCapabilityError)

# A curated message is surfaced verbatim; cap its length so an
# accidental novel-length message can't blow up a UI row (mirrors how a data
# source's ``last_test_message`` stays short and displayable).
_MAX_CURATED_LEN = 500

# Contract with ``frontend/src/lib/scanError.ts``: the UI shows a backend message
# verbatim only when it starts with "scan failed" and holds no raw-error marker such
# as ``host=`` or ``errno``. Any other text becomes a generic message, sometimes with
# the wrong cause. The prefix is added here so that no raise site can forget it.
SCAN_FAILED_PREFIX = "Scan failed"

# Surfaced verbatim, so it uses the scan form's UI labels rather than database
# column names.
NO_EVENT_NAMING_MSG = (
    "This scan has no Event type and no Event name column, so it cannot name "
    "any events. Set one under the scan's Configuration tab."
)

# Substrings that identify the failure category from an exception's text without
# echoing the (host/port/library-laden) text itself back to the user. The
# soft/hard time-limit errors carry no "timeout" word, so match them here too
# — a scan that runs into the task time limit is a data-source timeout in effect.
_TIMEOUT_HINTS = (
    "timeout",
    "timed out",
    "time out",
    "soft time limit",
    "time limit exceeded",
    "timelimitexceeded",
)
_CONNECTION_HINTS = (
    "connection refused",
    "could not connect",
    "connection reset",
    "connection aborted",
    "network is unreachable",
    "no route to host",
    "host is unreachable",
    "name or service not known",
    "getaddrinfo",
    "failed to resolve",
)


def is_transient_send_error(text: str | None) -> bool:
    """Return whether persisted error text indicates a transient network failure.

    Controls retry eligibility for alert and plan-change delivery jobs. Reuses
    the timeout and connection substrings that categorize scan failures.
    """
    if text is None:
        return False
    lowered = text.lower()
    return any(hint in lowered for hint in _TIMEOUT_HINTS + _CONNECTION_HINTS)


def _as_scan_failure(message: str) -> str:
    """Ensure ``message`` starts with ``SCAN_FAILED_PREFIX`` and fits ``_MAX_CURATED_LEN``.

    Idempotent so raise sites like ``_apply_name_format`` can include the prefix
    when budgeting their own 500-character output. Truncates last to bound UI rows.
    """
    text = message.strip()
    if not text.lower().startswith(SCAN_FAILED_PREFIX.lower()):
        text = f"{SCAN_FAILED_PREFIX}: {text}"
    return text[:_MAX_CURATED_LEN]


def user_facing_error(exc: Exception) -> str:
    """Map an exception to a safe user-facing message starting with ``SCAN_FAILED_PREFIX``.

    Curated exceptions in ``_CURATED_ERRORS`` pass through verbatim. All other
    exceptions drop raw text (log the full exception separately) and return a
    categorized summary.
    """
    if isinstance(exc, _CURATED_ERRORS):
        return _as_scan_failure(str(exc))
    text = str(exc).lower()
    if any(hint in text for hint in _TIMEOUT_HINTS):
        return f"{SCAN_FAILED_PREFIX}: the data source did not respond in time."
    if any(hint in text for hint in _CONNECTION_HINTS):
        return f"{SCAN_FAILED_PREFIX}: could not connect to the data source."
    # Self-hosted: the operator *is* support, so a "contact support" line is noise
    # — keep the message to the actionable fact and let them read the logs.
    return f"{SCAN_FAILED_PREFIX} due to an internal error."
