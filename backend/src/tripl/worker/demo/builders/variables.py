"""Variables builder: authored project variables and per-event overrides.

Creates variables from ``roster.variables()`` with their documented allowed
values, adds the ``product_id`` override on ``VARIABLE_DRIFT_EVENT``, and marks
``platform`` required on ``PLATFORM_REQUIRED_EVENT``. Observed value contexts
and value drift come later from the catalog scan.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.demo_warehouse import roster
from tripl.core.demo_warehouse.roster import DOCUMENTED_PRODUCTS, VARIABLE_DRIFT_EVENT
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.worker.demo.context import DemoContext

#: The event whose ``${platform}`` is listed as required.
PLATFORM_REQUIRED_EVENT = "Home Screen View"


async def build_variables(session: AsyncSession, ctx: DemoContext) -> None:
    for var_def in roster.variables():
        variable = Variable(
            project_id=ctx.project_id,
            branch_id=ctx.branch_id,
            name=var_def.name,
            source_name=var_def.name,
            variable_type="string",
            description=var_def.description,
            allowed_values=list(var_def.allowed_values),
        )
        session.add(variable)
        await session.flush()
        ctx.variable_ids[var_def.name] = variable.id

    session.add_all(
        [
            VariableEventValueOverride(
                project_id=ctx.project_id,
                branch_id=ctx.branch_id,
                variable_id=ctx.variable_ids["product_id"],
                event_id=ctx.event_ids[VARIABLE_DRIFT_EVENT],
                values=list(DOCUMENTED_PRODUCTS),
            ),
            VariableEventValueOverride(
                project_id=ctx.project_id,
                branch_id=ctx.branch_id,
                variable_id=ctx.variable_ids["platform"],
                event_id=ctx.event_ids[PLATFORM_REQUIRED_EVENT],
                values=None,
                required=True,
            ),
        ]
    )
    await session.flush()
