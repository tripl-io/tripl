"""The property contracts one scan checks for an event type (F23, #306)."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy.orm import Session

from tripl.core.adapters.base import FieldContractExpectation
from tripl.core.property_contracts import load_typed_properties, property_contract_expectations


def property_contract_expectations_for(
    session: Session,
    *,
    event_type_id: uuid.UUID,
    json_columns: Collection[str],
) -> list[FieldContractExpectation]:
    properties = load_typed_properties(
        session, event_type_ids=[event_type_id], json_columns=json_columns
    )
    return property_contract_expectations(properties.get(event_type_id, []))
