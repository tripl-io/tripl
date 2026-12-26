"""Add values to a property's documented list, within the cap its edit form accepts."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import HTTPException

from tripl.schemas.variable import MAX_ALLOWED_VALUES


def merge_allowed_values(base: Sequence[str], extra: Sequence[str]) -> list[str]:
    """``base`` followed by the values of ``extra`` it lacks; 422 past the cap."""
    merged = list(dict.fromkeys([*base, *extra]))
    if len(merged) > max(MAX_ALLOWED_VALUES, len(base)):
        raise HTTPException(
            status_code=422,
            detail=(
                f"The list would hold {len(merged)} allowed values; "
                f"at most {MAX_ALLOWED_VALUES} are kept."
            ),
        )
    return merged
