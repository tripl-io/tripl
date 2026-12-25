"""A JSON log line carries tripl's keys and the ``extra`` ones, no LogRecord internals."""

from __future__ import annotations

import asyncio
import json
import logging

from tripl.logging_config import _JsonFormatter


def _line(**extra: object) -> dict[str, object]:
    record = logging.getLogger("t").makeRecord(
        "t", logging.INFO, __file__, 1, "hello %s", ("you",), None, extra=extra or None
    )
    return json.loads(_JsonFormatter().format(record))


def test_a_plain_record_adds_no_key_of_its_own() -> None:
    assert set(_line()) == {"ts", "level", "logger", "msg", "request_id"}


async def test_a_record_made_inside_a_task_adds_no_key_either() -> None:
    line = await asyncio.create_task(asyncio.to_thread(_line))
    assert "taskName" not in line and "taskName" not in _line()


def test_extra_keys_are_kept() -> None:
    assert _line(org="acme")["org"] == "acme"
