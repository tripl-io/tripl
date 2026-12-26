"""The demo recipe's authored half run alone, with nothing observed in between."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.services.demo.context import DemoContext
from tripl.services.demo.scenario import finish_authored_content, seed_authored_plan


async def seed_demo_content(session: AsyncSession, ctx: DemoContext) -> None:
    """Run every authored builder in order (no commit)."""
    await seed_authored_plan(session, ctx)
    await finish_authored_content(session, ctx)
