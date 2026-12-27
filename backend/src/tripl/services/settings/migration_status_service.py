"""Which alembic revision this instance's database is stamped with.

Compose runs ``migrate`` before the app, but a manual deploy can skip
``alembic upgrade head``, and a constraint-only migration changes nothing a probe
can see. So the revision is read from the database.

Every read returns unknown instead of raising: the platform-admin settings page
must not answer 500 because a revision could not be read.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

import tripl

logger = logging.getLogger(__name__)

#: Package-relative ``backend/alembic`` directory (matching ``tests/relevance/conftest.py``)
#: instead of ``alembic.ini``'s cwd-relative ``script_location``. Copied into the
#: runtime image by ``backend/Dockerfile``.
_ALEMBIC_DIR = Path(tripl.__file__).resolve().parents[2] / "alembic"


@dataclass(frozen=True)
class MigrationStatus:
    """What the database is at, what this build ships, and whether they agree."""

    #: Stamped in ``alembic_version``. ``None`` is an honest unknown: no row, no
    #: table, or the database could not be reached.
    applied_revision: str | None
    #: The single head of the migration graph this build carries.
    head_revision: str | None
    #: ``None`` whenever either side above is unknown — never guessed.
    up_to_date: bool | None


UNKNOWN = MigrationStatus(None, None, None)


def _status(applied: str | None, head: str | None) -> MigrationStatus:
    up_to_date = None if applied is None or head is None else applied == head
    return MigrationStatus(applied, head, up_to_date)


@functools.cache
def head_revision() -> str | None:
    """Return the single migration head shipped by this build, cached per process.

    Lazy so worker imports never touch disk or raise. Uses :class:`ScriptDirectory`
    directly instead of ``Config(alembic.ini)`` so it does not depend on cwd or
    reconfigure logging via ``fileConfig``.
    """
    try:
        heads = ScriptDirectory(str(_ALEMBIC_DIR)).get_heads()
    except Exception:
        logger.warning(
            "Could not read the alembic script directory at %s", _ALEMBIC_DIR, exc_info=True
        )
        return None
    if len(heads) != 1:
        # ``test_alembic_revisions.py::test_alembic_chain_starts_at_the_baseline_and_has_one_head``
        # enforces a single head; multiple heads cannot be reported unambiguously.
        logger.warning("Expected exactly one alembic head, found %d", len(heads))
        return None
    return heads[0]


def _read_applied(sync_session: Session) -> str | None:
    connection = sync_session.connection()
    # Probe the catalog rather than blind-SELECTing a table that may not exist.
    # On PostgreSQL a failed statement aborts the request-scoped transaction, so
    # a missing table would poison whatever this session touched next; and in the
    # test suite the table never exists at all, because that schema is built by
    # ``Base.metadata.create_all`` and never runs the migration chain.
    if not sa.inspect(connection).has_table("alembic_version"):
        return None
    rows = connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalars().all()
    if len(rows) != 1:
        # 0 = never stamped; >1 = several heads stamped, which cannot honestly be
        # summarised as one revision.
        logger.warning("alembic_version holds %d rows; expected exactly one", len(rows))
        return None
    return str(rows[0])


async def get_migration_status(session: AsyncSession) -> MigrationStatus:
    """Applied revision vs. the head this build ships. Never raises.

    The applied revision is read live on purpose while the head is cached: an
    operator can run the ``migrate`` one-shot against a running instance, and
    watching that land is the whole point of reporting this.
    """
    try:
        applied = await session.run_sync(_read_applied)
    except Exception:
        logger.warning("Could not read the applied alembic revision", exc_info=True)
        applied = None
    return _status(applied, await asyncio.to_thread(head_revision))
