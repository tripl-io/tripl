from __future__ import annotations

import uuid

from sqlalchemy import (
    JSON,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class FactTable(UUIDMixin, TimestampMixin, Base):
    """Project-scoped reusable fact-table SELECT, column metadata, and filters.

    Not plan-branched (mirrors ``MetricDefinition``). Referenced by ``fact``
    metrics via ``MetricDefinition.fact_table_id``. The collector runs ``sql`` as
    stored, without checking it again, so user SQL must pass the validators in
    ``schemas/fact_table`` before it is saved.
    """

    __tablename__ = "fact_tables"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_fact_table_project_name"),
        Index("ix_fact_table_project_order", "project_id", "order"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))

    # --- Catalog presentation (mirrors MetricDefinition) ---
    name: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    color: Mapped[str] = mapped_column(String(7), default="#6366f1")
    order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # --- Source binding ---
    # NULLable: keep the fact table when its data source is deleted (SET NULL).
    data_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("data_sources.id", ondelete="SET NULL"), nullable=True
    )

    # --- Rowset definition ---
    # Read-only SELECT/CTE defining the rowset (validated in ``schemas/fact_table``).
    sql: Mapped[str] = mapped_column(Text)
    # Column used to bucket rows over time.
    timestamp_column: Mapped[str] = mapped_column(String(255))

    # Introspected column descriptors: [{"name": str, "type": str, "native_type"?: str}].
    columns: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list, server_default="[]")
    # Identifier column names (e.g. user_id) usable for ``count_distinct``.
    identifier_columns: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    # Reusable named row filters: [{"name": str, "sql": str}].
    row_filters: Mapped[list[dict[str, str]]] = mapped_column(
        JSON, default=list, server_default="[]"
    )
