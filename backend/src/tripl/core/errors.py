"""Curated collection exceptions whose message is safe to show to users verbatim."""

from __future__ import annotations


class CollectionError(Exception):
    """A failure whose message is safe to surface to end users verbatim.

    Raised for controlled, user-actionable conditions (a configuration problem,
    a hit row limit, an invalid filter). Non-curated exceptions are logged in
    full and replaced with a generic summary on user-facing fields.
    """
