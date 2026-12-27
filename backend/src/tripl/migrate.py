"""Database migration runner: core schema, demo warehouse, then extensions.

Runs ``alembic upgrade head`` using ``alembic.ini`` in the working directory.
Demo warehouse provisioning runs next and warns without failing so missing DB
privileges fall back to the in-memory engine. Extension callables under the
``tripl.migrations`` entry point group run last in name order because their
tables reference core tables; each extension maintains its own Alembic version
table.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path

from alembic import command
from alembic.config import Config

logger = logging.getLogger(__name__)

MIGRATIONS_GROUP = "tripl.migrations"


def upgrade_core(config_path: Path = Path("alembic.ini")) -> None:
    """``alembic upgrade head`` for the core schema."""
    command.upgrade(Config(str(config_path)), "head")


def extension_upgrades() -> list[tuple[str, Callable[[], None]]]:
    """The installed extensions' migration callables, by entry point name."""
    found: list[tuple[str, Callable[[], None]]] = []
    for point in sorted(entry_points(group=MIGRATIONS_GROUP), key=lambda p: p.name):
        upgrade = point.load()
        if not callable(upgrade):
            raise TypeError(f"{point.value} in {MIGRATIONS_GROUP} is not callable")
        found.append((point.name, upgrade))
    return found


def provision_demo_warehouse() -> None:
    """Create or repair the demo warehouse; warns instead of failing."""
    from tripl.core.demo_warehouse.provision import provision

    try:
        provision()
    except Exception:
        # provision() reports what it could not do itself; this is the backstop
        # for the unexpected, so that a demo nicety never fails a migration.
        logger.exception("migrate.demo_warehouse provisioning failed; demos use memory")


def main() -> None:
    upgrade_core()
    provision_demo_warehouse()
    for name, upgrade in extension_upgrades():
        logger.info("migrate.extension name=%s", name)
        upgrade()


if __name__ == "__main__":
    main()
