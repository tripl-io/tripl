"""Every datetime column of the schema reads back as aware UTC, on SQLite too."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from tripl.models import Base
from tripl.models.base import UtcDateTime

_COLUMNS = [
    column
    for table in Base.metadata.sorted_tables
    for column in table.columns
    if isinstance(column.type, sa.DateTime | UtcDateTime)
]


@pytest.mark.parametrize("column", _COLUMNS, ids=str)
def test_every_datetime_column_uses_the_one_type(column: sa.Column[datetime]) -> None:
    assert isinstance(column.type, UtcDateTime)
    ddl = column.type.compile(dialect=postgresql.dialect())
    assert ddl == "TIMESTAMP WITH TIME ZONE"


def test_a_round_trip_through_sqlite_keeps_the_instant(sync_engine: sa.Engine) -> None:
    noon = datetime(2026, 9, 1, 12, tzinfo=UTC)
    spellings = [
        noon,
        noon.replace(tzinfo=None),
        noon.astimezone(timezone(timedelta(hours=5, minutes=30))),
    ]
    metadata = sa.MetaData()
    table = sa.Table("moments", metadata, sa.Column("at", Base.type_annotation_map[datetime]))
    with sync_engine.begin() as connection:
        metadata.create_all(connection)
        connection.execute(table.insert(), [{"at": value} for value in spellings])
        stored = connection.execute(sa.select(table.c.at)).scalars().all()
        latest = connection.execute(sa.select(sa.func.max(table.c.at))).scalar_one()
    assert [(value, value.tzinfo) for value in (*stored, latest)] == [(noon, UTC)] * 4
