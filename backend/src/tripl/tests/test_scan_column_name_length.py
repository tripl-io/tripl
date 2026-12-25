"""Every scan request model bounds a column name to the width it is stored in."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import String

from tripl.models.scan_config import ScanConfig
from tripl.schemas.scan_config import ScanConfigCreate, ScanConfigUpdate, ScanDryRunRequest

_WIDTHS = {
    column.name: column.type.length
    for column in ScanConfig.__table__.columns
    if column.name.endswith("_column") and isinstance(column.type, String) and column.type.length
}


@pytest.mark.parametrize("model", [ScanConfigCreate, ScanConfigUpdate, ScanDryRunRequest])
@pytest.mark.parametrize("column", sorted(_WIDTHS))
def test_a_name_wider_than_its_column_is_refused(model: type[BaseModel], column: str) -> None:
    assert column in model.model_fields
    with pytest.raises(ValidationError) as refused:
        model.model_validate({column: "c" * (_WIDTHS[column] + 1)})
    assert ((column,), "string_too_long") in [
        (error["loc"], error["type"]) for error in refused.value.errors()
    ]


def test_the_columns_named_by_a_scan_are_covered() -> None:
    assert {"event_type_column", "time_column", "platform_column"} <= _WIDTHS.keys()
