"""The in-memory SQL engine over rows a test owns.

Not a test module. ``RowsAdapter`` runs the real ``InMemorySqlAdapter`` over two
lists of dicts, ``_events`` and ``_orders``; ``fixture_events`` and
``fixture_orders`` build a small, deterministic month of them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import override

from tripl.core.adapters.base import SchemaTable
from tripl.core.adapters.memory_sql import InMemorySqlAdapter

type MemoryRow = dict[str, object]

_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "events": (
        ("event_time", "timestamptz"),
        ("event_type", "text"),
        ("event_name", "text"),
        ("screen_name", "text"),
        ("platform", "text"),
        ("button_id", "text"),
        ("product_id", "text"),
        ("amount", "numeric"),
        ("currency", "text"),
        ("app_version", "text"),
        ("user_id", "text"),
        ("session_id", "text"),
    ),
    "orders": (
        ("created_at", "timestamptz"),
        ("amount", "numeric"),
        ("currency", "text"),
        ("user_id", "text"),
        ("country", "text"),
        ("status", "text"),
    ),
}

# (event_type, event_name, screen_name, button_id, product_id, amount, currency)
_EVENTS: tuple[tuple[object, ...], ...] = (
    ("screen_view", "Home Screen View", "home", None, None, None, None),
    ("click", "Buy Button Click", "paywall", "buy_now", None, None, None),
    ("purchase", "Purchase Completed", "paywall", None, "prod_monthly", 9.99, "USD"),
    ("click", "Share Button Click", None, "share", None, None, None),
)
_PLATFORMS = ("ios", "android", "ios", "web", "ios")
_COUNTRIES = ("US", "GB", "US", "DE", "US", "GB", "FR", "CA", "JP")
_STATUSES = ("completed", "pending", "completed", "completed", "refunded", "completed", "failed")


def fixture_events(anchor: datetime, days: int = 30) -> list[MemoryRow]:
    """Four events an hour over the ``days`` before ``anchor``, oldest first."""
    rows: list[MemoryRow] = []
    for index in range(days * 24 * len(_EVENTS)):
        hour, slot = divmod(index, len(_EVENTS))
        moment = anchor - timedelta(days=days) + timedelta(hours=hour, minutes=slot * 15)
        kind, name, screen, button, product, amount, currency = _EVENTS[slot]
        rows.append(
            {
                "event_time": moment,
                "event_type": kind,
                "event_name": name,
                "screen_name": screen,
                "platform": _PLATFORMS[index % len(_PLATFORMS)],
                "button_id": button,
                "product_id": product,
                "amount": amount,
                "currency": currency,
                "app_version": f"1.{index % 3}.0",
                "user_id": f"u{index % 50}",
                "session_id": f"s{index % 90}",
            }
        )
    return rows


def fixture_orders(anchor: datetime, days: int = 30) -> list[MemoryRow]:
    """Sixteen orders a day over the ``days`` before ``anchor``, oldest first."""
    return [
        {
            "created_at": anchor - timedelta(days=days) + timedelta(minutes=90 * index),
            "amount": 5.0 + (index * 37 % 195),
            "currency": "EUR" if index % 4 == 3 else "USD",
            "user_id": f"u{index % 11}",
            "country": _COUNTRIES[index % len(_COUNTRIES)],
            "status": _STATUSES[index % len(_STATUSES)],
        }
        for index in range(days * 16)
    ]


class RowsAdapter(InMemorySqlAdapter):
    """``InMemorySqlAdapter`` over the ``events`` and ``orders`` it is given."""

    def __init__(
        self, events: list[MemoryRow] | None = None, orders: list[MemoryRow] | None = None
    ) -> None:
        self._events = events or []
        self._orders = orders or []

    @classmethod
    def month_before(cls, anchor: datetime) -> RowsAdapter:
        return cls(events=fixture_events(anchor), orders=fixture_orders(anchor))

    @override
    def close(self) -> None:
        return None

    @override
    def test_connection(self) -> bool:
        return True

    @override
    def get_schema_tables(self) -> list[SchemaTable]:
        raise NotImplementedError

    @override
    def _columns_for_table(self, table: str) -> tuple[tuple[str, str], ...]:
        return _COLUMNS[table]

    @override
    def _rows_for_table(
        self,
        table: str,
        time_column: str | None,
        time_from: datetime | None,
        time_to: datetime | None,
    ) -> list[MemoryRow]:
        return self._orders if table == "orders" else self._events
