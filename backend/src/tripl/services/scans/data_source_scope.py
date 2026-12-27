"""Single ownership-based rule deciding which data sources a project may use.

Request doors call :func:`load_project_data_source`; sync collectors re-apply
:func:`data_source_out_of_project_scope` to stored ids. Access is decided by
ownership rather than ``ScanConfig`` binding because ``sql`` metrics need no
scan, creating scans is org-admin-only, and updates re-check the stored source.
"""

import uuid
from collections.abc import Collection

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.data_source import DataSource
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig

# Uniform 404 wording across "missing" and "out of scope": project-scoped API
# keys cannot access slug-less ``/data-sources`` routes, so distinct messages
# here would let them enumerate another project's data source ids.
DATA_SOURCE_NOT_AVAILABLE = "Data source is not available in this project."


def data_source_out_of_project_scope(
    data_source: DataSource,
    *,
    project_id: uuid.UUID,
    project_organization_id: uuid.UUID,
    scanning_project_ids: Collection[uuid.UUID],
) -> bool:
    """Return True when ``data_source`` belongs to another organization or project.

    Pure predicate shared by request doors and sync collectors. Refuses sources
    in another organization, owned by another project, or workspace-global
    (``project_id IS NULL``) and scanned only by other projects. Allows
    unscanned workspace-global sources and sources owned by ``project_id`` even
    without a ``ScanConfig``.
    """
    if data_source.organization_id != project_organization_id:
        return True
    if data_source.project_id is not None:
        return data_source.project_id != project_id
    # NULL means shared, so a source nobody scans is everyone's. One that some
    # other project scans — and this one does not — is theirs in all but the
    # column, and an editor here should not borrow its credential.
    return bool(scanning_project_ids) and project_id not in scanning_project_ids


async def project_organization_id(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID:
    """The organization ``project_id`` belongs to, for the org half of the rule."""
    org_id = await session.scalar(select(Project.organization_id).where(Project.id == project_id))
    if org_id is None:
        msg = f"Project {project_id} does not exist"
        raise LookupError(msg)
    return org_id


async def scanning_project_ids_for(
    session: AsyncSession, data_source: DataSource
) -> set[uuid.UUID]:
    """Every project with a ``ScanConfig`` bound to this source — or nothing.

    Skipped for an owned source, where ``data_source_out_of_project_scope``
    ignores the set and the column decides on its own; one query otherwise.
    """
    if data_source.project_id is not None:
        return set()
    rows = await session.execute(
        select(ScanConfig.project_id).where(ScanConfig.data_source_id == data_source.id)
    )
    return set(rows.scalars().all())


async def load_project_data_source(
    session: AsyncSession, project_id: uuid.UUID, data_source_id: uuid.UUID
) -> DataSource:
    """The data source, or a 404 when it is missing or another project's.

    A data source id selects the warehouse CREDENTIAL the project's SQL runs
    under, and a saved metric then runs it unattended on every catalog tick, so
    the id is never resolved without the project.
    """
    data_source = await session.get(DataSource, data_source_id)
    if data_source is None or data_source_out_of_project_scope(
        data_source,
        project_id=project_id,
        project_organization_id=await project_organization_id(session, project_id),
        scanning_project_ids=await scanning_project_ids_for(session, data_source),
    ):
        raise HTTPException(status_code=404, detail=DATA_SOURCE_NOT_AVAILABLE)
    return data_source


def usable_by_project_clause(
    project_id: uuid.UUID, organization_id: uuid.UUID
) -> ColumnElement[bool]:
    """SQL equivalent of :func:`data_source_out_of_project_scope` (negated).

    Matches sources in ``organization_id`` that are owned by ``project_id``, or
    have ``project_id IS NULL`` and are scanned by ``project_id`` or by no
    project at all.
    """
    scanned_here = exists().where(
        ScanConfig.data_source_id == DataSource.id, ScanConfig.project_id == project_id
    )
    scanned_elsewhere = exists().where(
        ScanConfig.data_source_id == DataSource.id, ScanConfig.project_id != project_id
    )
    return and_(
        DataSource.organization_id == organization_id,
        or_(
            DataSource.project_id == project_id,
            and_(DataSource.project_id.is_(None), or_(scanned_here, ~scanned_elsewhere)),
        ),
    )
