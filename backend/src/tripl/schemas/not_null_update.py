"""Reject explicit ``null`` on PATCH fields mapped to NOT NULL columns.

Partial-update schemas annotate fields ``X | None = None`` so
``model_dump(exclude_unset=True)`` distinguishes omitted fields from provided
ones. Without this guard, an explicit ``null`` passes validation and causes a
DB ``IntegrityError`` (HTTP 500) instead of a 422 naming the field.

Include only fields backed by genuinely NOT NULL columns. Omit nullable columns
(such as ``owner_id``) where an explicit ``null`` clears the value.
"""

from collections.abc import Collection, Mapping


def reject_explicit_nulls(data: object, not_null_fields: Collection[str]) -> object:
    """Reject mappings containing explicit ``None`` for any field in ``not_null_fields``.

    Used as a ``mode="before"`` model validator so one check covers all column
    types. Non-mapping inputs pass through unchanged for Pydantic to reject.
    """
    if not isinstance(data, Mapping):
        return data
    nulled = sorted(field for field in not_null_fields if field in data and data[field] is None)
    if nulled:
        fields = ", ".join(nulled)
        msg = f"Field(s) cannot be null: {fields}. Omit a field to leave it unchanged."
        raise ValueError(msg)
    return data
