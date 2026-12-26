"""A signal holding two verdict rows is read by the newest one, hiding included.

Setting a verdict replaces the others, so two rows only come from a race or from
older data; "expected" hides a signal, the other verdicts do not.
"""

from __future__ import annotations

import itertools
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.models.domain_enums import SignalVerdict
from tripl.models.signal_triage import SignalTriage
from tripl.services.signals import signal_triage_service
from tripl.tests._signal_triage import _BUCKET, _project_id, _seed
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_the_newest_of_two_verdicts_decides_whether_the_signal_is_hidden(
    client: AsyncClient,
) -> None:
    seeded = await _seed(client)
    project_id = await _project_id(seeded.slug)
    scan_config_id = uuid.UUID(seeded.scan_config_id)
    now = datetime.now(UTC)

    for older, newer in itertools.permutations(SignalVerdict, 2):
        async with TestSessionLocal() as session:
            session.add_all(
                SignalTriage(
                    project_id=project_id,
                    scan_config_id=scan_config_id,
                    scope_type="event_type",
                    scope_ref=seeded.event_type_id,
                    action=verdict.value,
                    bucket=_BUCKET,
                    note=verdict.value,
                    created_at=set_at,
                    updated_at=set_at,
                )
                for verdict, set_at in ((older, now - timedelta(hours=1)), (newer, now))
            )
            await session.flush()
            index = (await signal_triage_service.load_triage_indexes(session, [project_id]))[
                project_id
            ]
            await session.rollback()

        key = signal_triage_service.signal_key(
            scan_config_id, "event_type", seeded.event_type_id, _BUCKET
        )
        expected = newer is SignalVerdict.expected
        state = index.state_for(key)
        assert (state.expected, state.hidden, index.hides(key)) == (expected,) * 3, (older, newer)
        assert state.expected_note == ("expected" if expected else None)
