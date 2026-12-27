import uuid
from typing import Any, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from tripl.core.safe_regex import PatternError, compile_pattern
from tripl.models.domain_enums import FieldDefinitionType, Sensitivity
from tripl.schemas.integers import Int32
from tripl.schemas.not_null_update import reject_explicit_nulls


class _FieldContract(BaseModel):
    contract_required_max_null_rate: float | None = Field(None, ge=0, le=1)
    contract_regex: str | None = Field(None, min_length=1, max_length=500)
    # Reject ``NaN`` and infinities at the API boundary (adapters also treat
    # non-finite bounds as inert; see ``core/adapters/base.py``). Branch copy,
    # revert, and merge write ORM columns directly without this schema.
    contract_min_value: float | None = Field(None, allow_inf_nan=False)
    contract_max_value: float | None = Field(None, allow_inf_nan=False)

    @field_validator("contract_regex")
    @classmethod
    def validate_contract_regex(cls, value: str | None) -> str | None:
        """Screen regex syntax via ``core.safe_regex``; not a dialect guarantee.

        Catches malformed patterns and those ``core.safe_regex`` cannot run.
        Warehouse adapters probe dialect support per engine and skip patterns
        an engine rejects (see ``core/adapters/base.py``).
        """
        if value is None:
            return None
        try:
            compile_pattern(value)
        except PatternError as exc:
            raise ValueError(f"Invalid regex: {exc}") from exc
        return value

    @model_validator(mode="after")
    def validate_contract_range(self) -> Self:
        if (
            self.contract_min_value is not None
            and self.contract_max_value is not None
            and self.contract_min_value > self.contract_max_value
        ):
            raise ValueError("contract_min_value must be <= contract_max_value")
        return self


class FieldDefinitionCreate(_FieldContract):
    name: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=255)
    field_type: FieldDefinitionType
    is_required: bool = False
    enum_options: list[str] | None = None
    description: str = ""
    order: Int32 = 0
    sensitivity: Sensitivity = Sensitivity.none
    contract_max_bad_rate: float = Field(0.0, ge=0, le=1)


# NOT NULL ``FieldDefinition`` columns where explicit ``null`` in PATCH must
# 422 (see ``schemas/not_null_update``). Omitted: nullable ``enum_options`` and
# ``contract_*`` bounds (null clears), and ``contract_max_bad_rate`` (null
# resets to 0.0 in ``update_field``).
_FIELD_NOT_NULL_UPDATE_FIELDS = frozenset(
    {
        "display_name",
        "field_type",
        "is_required",
        "description",
        "order",
        "sensitivity",
    }
)


class FieldDefinitionUpdate(_FieldContract):
    display_name: str | None = Field(None, min_length=1, max_length=255)
    field_type: FieldDefinitionType | None = None
    is_required: bool | None = None
    enum_options: list[str] | None = None
    description: str | None = None
    order: Int32 | None = None
    sensitivity: Sensitivity | None = None
    contract_max_bad_rate: float | None = Field(None, ge=0, le=1)

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: object) -> object:
        return reject_explicit_nulls(data, _FIELD_NOT_NULL_UPDATE_FIELDS)


class FieldDefinitionResponse(BaseModel):
    id: uuid.UUID
    event_type_id: uuid.UUID
    name: str
    display_name: str
    field_type: FieldDefinitionType
    is_required: bool
    enum_options: list[Any] | None
    description: str
    order: int
    sensitivity: Sensitivity
    contract_required_max_null_rate: float | None
    contract_regex: str | None
    contract_min_value: float | None
    contract_max_value: float | None
    contract_max_bad_rate: float

    model_config = {"from_attributes": True}


class FieldReorder(BaseModel):
    field_ids: list[uuid.UUID]


class FieldDefinitionBulkCreate(BaseModel):
    fields: list[FieldDefinitionCreate] = Field(min_length=1)
