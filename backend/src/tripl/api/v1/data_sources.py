import uuid

from fastapi import APIRouter, Depends

from tripl.api.audit import AuditDep
from tripl.api.deps import (
    CurrentUserDep,
    OrgMemberUserDep,
    OwnerUserDep,
    SessionDep,
    get_editor_user,
    get_owner_user,
    refuse_on_public_demo,
)
from tripl.schemas.data_source import (
    ConnectionSettingsResponse,
    DataSourceConnectionTest,
    DataSourceConnectionTestResponse,
    DataSourceCreate,
    DataSourceResponse,
    DataSourceTestResponse,
    DataSourceUpdate,
)
from tripl.schemas.data_source_schema import DataSourceSchemaResponse
from tripl.services.projects import project_access
from tripl.services.projects.project_access import member_project_ids
from tripl.services.scans import datasource_schema_service, datasource_service

router = APIRouter(
    prefix="/data-sources",
    tags=["data-sources"],
)
_owner_required = [Depends(get_owner_user)]
# Schema inspection exposes the warehouse's table and column names, so viewers
# must not reach it. Without a ``slug`` in the path this gate checks only write
# scope and organization membership. ``authorize_schema_access`` in the route
# checks for an editor, so do not drop that call as redundant.
_editor_required = [Depends(get_editor_user)]

# A visitor to a public demo explores the synthetic source the demo generator
# adds; connecting to anything else is the host's network, not theirs.
_own_warehouses_refused = Depends(refuse_on_public_demo("connect to warehouses of your own"))


# Redact connection details and ``last_test_message`` (which quotes hosts and
# driver errors) for anyone who is not an org owner or admin, including
# platform admins. Keep identity fields (id, project_id, name, db_type,
# is_synthetic, last_test status/time, timestamps) and the response schema so
# pickers work without leaking internal network topology or credentials.
def _redact_connection(ds: DataSourceResponse) -> DataSourceResponse:
    """Strip warehouse connection metadata from a data source for non-admins."""
    return ds.model_copy(
        update={
            "host": "",
            "port": 0,
            "database_name": "",
            "username": "",
            "password_set": False,
            "timeout_seconds": None,
            "json_path_discovery": None,
            "connection_settings": ConnectionSettingsResponse(),
            "last_test_message": None,
        }
    )


def _visible_to(ds: DataSourceResponse, is_admin: bool) -> DataSourceResponse:
    """``ds`` unredacted for an org owner/admin of the bound organization, else redacted.

    ``is_admin`` is computed once per request
    (:func:`tripl.services.projects.project_access.is_org_admin`).
    """
    if is_admin:
        return ds
    return _redact_connection(ds)


@router.get("", response_model=list[DataSourceResponse])
async def list_data_sources(
    session: SessionDep, current_user: OrgMemberUserDep
) -> list[DataSourceResponse]:
    sources = await datasource_service.list_data_sources(
        session, visible_project_ids=await member_project_ids(session, current_user)
    )
    is_admin = await project_access.is_org_admin(session, current_user)
    return [_visible_to(ds, is_admin) for ds in sources]


@router.post(
    "",
    response_model=DataSourceResponse,
    status_code=201,
    dependencies=[_own_warehouses_refused],
)
async def create_data_source(
    session: SessionDep,
    data: DataSourceCreate,
    _current_user: OwnerUserDep,
    audit: AuditDep,
) -> DataSourceResponse:
    ds = await datasource_service.create_data_source(session, data)
    await audit("data_source.create", ds, payload=data)
    return ds


@router.post(
    "/test",
    response_model=DataSourceConnectionTestResponse,
    dependencies=[*_owner_required, _own_warehouses_refused],
)
async def test_unsaved_data_source_connection(
    data: DataSourceConnectionTest,
) -> DataSourceConnectionTestResponse:
    """Test unsaved warehouse connection settings without storing credentials.

    Requires an org owner or admin browser session. Returns 422 for invalid
    configurations (matching create validation). Valid configurations return 200
    with ``success: false`` when the warehouse is unreachable or rejects login.
    """
    return await datasource_service.test_unsaved_connection(data)


@router.get("/{ds_id}", response_model=DataSourceResponse)
async def get_data_source(
    session: SessionDep, ds_id: uuid.UUID, current_user: OrgMemberUserDep
) -> DataSourceResponse:
    ds = await datasource_service.get_data_source(
        session, ds_id, visible_project_ids=await member_project_ids(session, current_user)
    )
    return _visible_to(ds, await project_access.is_org_admin(session, current_user))


@router.get(
    "/{ds_id}/schema", response_model=DataSourceSchemaResponse, dependencies=_editor_required
)
async def get_data_source_schema(
    session: SessionDep, ds_id: uuid.UUID, current_user: CurrentUserDep
) -> DataSourceSchemaResponse:
    await datasource_schema_service.authorize_schema_access(session, ds_id, current_user)
    return await datasource_schema_service.get_schema_tables(session, ds_id)


@router.patch("/{ds_id}", response_model=DataSourceResponse, dependencies=[_own_warehouses_refused])
async def update_data_source(
    session: SessionDep,
    ds_id: uuid.UUID,
    data: DataSourceUpdate,
    _current_user: OwnerUserDep,
    audit: AuditDep,
) -> DataSourceResponse:
    ds = await datasource_service.update_data_source(session, ds_id, data)
    await audit("data_source.update", ds, payload=data.model_dump(exclude_unset=True))
    return ds


@router.delete("/{ds_id}", status_code=204)
async def delete_data_source(
    session: SessionDep,
    ds_id: uuid.UUID,
    _current_user: OwnerUserDep,
    audit: AuditDep,
) -> None:
    name = await datasource_service.delete_data_source(session, ds_id)
    await audit("data_source.delete", target_id=ds_id, target_name=name)


@router.post(
    "/{ds_id}/test",
    response_model=DataSourceTestResponse,
    dependencies=_owner_required,
)
async def test_data_source_connection(
    session: SessionDep, ds_id: uuid.UUID
) -> DataSourceTestResponse:
    return await datasource_service.test_data_source_connection(session, ds_id)
