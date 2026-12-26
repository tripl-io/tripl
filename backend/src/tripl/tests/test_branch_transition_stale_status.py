"""A status transition decides on the branch's committed row, not on a cached one.

The interleaving with a merge in flight is in ``test_merge_races_pg``; row locks
exist only on PostgreSQL. Here the row changes under a session that has already
read it, which is what a transition sees once a merge it waited for commits.
"""

from __future__ import annotations

import uuid
from typing import get_args

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select, update

from tripl.models.plan_branch import BranchStatus, PlanBranch
from tripl.models.user import User
from tripl.schemas.plan_branch import BranchTransitionAction
from tripl.services.plan.plan_branch_transition_service import _TRANSITIONS, transition_branch
from tripl.tests._plan_branches import _create_branch, _seed_plan
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
@pytest.mark.parametrize("action", get_args(BranchTransitionAction))
async def test_no_transition_overwrites_a_merge_committed_after_the_first_read(
    client: AsyncClient, action: BranchTransitionAction
) -> None:
    slug = f"stale-{action.replace('_', '-')}"
    await _seed_plan(client, slug)
    branch_id = uuid.UUID(await _create_branch(client, slug))
    legal_status = sorted(_TRANSITIONS[action][0])[0]

    async with TestSessionLocal() as session:
        user_id = await session.scalar(select(User.id).limit(1))
        assert user_id is not None
        cached = await session.get(PlanBranch, branch_id)
        assert cached is not None
        cached.status = legal_status
        await session.commit()
        # The merge's write, with this session's identity map left as it was.
        await session.execute(
            update(PlanBranch)
            .where(PlanBranch.id == branch_id)
            .values(status=BranchStatus.merged.value)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        assert cached.status == legal_status

        with pytest.raises(HTTPException) as refused:
            await transition_branch(session, slug, branch_id, action, user_id)
    assert refused.value.status_code == 400

    async with TestSessionLocal() as session:
        status = await session.scalar(select(PlanBranch.status).where(PlanBranch.id == branch_id))
    assert status == BranchStatus.merged.value
