import json
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import Row, and_, delete, false, func, not_, or_, select
from sqlalchemy import update as sql_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased, noload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import ScalarSelect

from tripl import cache
from tripl.alerting_matching import rule_covers_event
from tripl.core.id_chunks import chunked
from tripl.core.name_template import (
    VARIABLE_TOKEN_PATTERN,
    apply_name_format,
    resolve_dotted_keys,
)
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.domain_enums import enum_text
from tripl.models.event import Event, EventStatus
from tripl.models.event_change import (
    EVENT_CHANGE_SOURCE_SCAN,
    SCAN_AUTHOR_LABEL,
    EventChange,
    create_event_change,
)
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_metric import EventMetric
from tripl.models.event_tag import EventTag
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.subscription import Subscription, SubscriptionEntityType
from tripl.models.user import User
from tripl.models.variable import Variable
from tripl.schemas.event import (
    META_VALUE_MAX_BYTES,
    EventBulkDelete,
    EventBulkUpdate,
    EventCreate,
    EventFieldValueIn,
    EventIdentityHolder,
    EventIdentityHoldersResponse,
    EventMetaValueIn,
    EventMove,
    EventReorder,
    EventUpdate,
)
from tripl.services.events.event_comment_service import (
    events_with_open_questions,
    open_question_counts,
)
from tripl.services.events.event_field_observation_service import attach_event_field_observations
from tripl.services.events.event_health_sort import order_page_by_health
from tripl.services.events.event_reference_cleanup import drop_dangling_event_references
from tripl.services.events.lifecycle_service import attach_event_findings, attach_list_warnings
from tripl.services.events.property_events_service import property_event_ids
from tripl.services.events.schema_drift_service import get_drift_counts_by_event_type
from tripl.services.events.shadow_identity import scan_identity_column
from tripl.services.events.variable_value_service import attach_event_field_variable_values
from tripl.services.notifications import notification_announce, subscription_service
from tripl.services.plan.branch_counterparts import (
    attach_main_last_seen,
    has_live_origin,
    main_counterparts,
    metrics_row_for,
)
from tripl.services.plan.branch_event_threads import rescue_branch_event_threads
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id, resolve_branch_id
from tripl.services.projects.owner_membership import require_project_member_owners
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.services.scans.scan_config_lookup import (
    governing_name_format,
    load_governing_scan_configs,
)
from tripl.services.search.search_service import reindex_project_branch

HEALTH_SORT_MAIN_ONLY = "Health sort is available on the main plan"

_TRACKED_FIELDS = (
    "status",
    "name",
    "title",
    "description",
    "required_presence_threshold",
    "sunset_at",
    "superseded_by_event_id",
)
# Columns a PATCH stores exactly as sent.
_PLAIN_UPDATE_FIELDS = (
    "name",
    "description",
    "status",
    "sunset_at",
    "required_presence_threshold",
    "metric_breakdown_columns",
    "reviewed",
)
# The shared ``${token}`` grammar, defined in ``core.name_template``.
_TEMPLATE_TOKEN_PATTERN = VARIABLE_TOKEN_PATTERN
# Allow any raw path a scan can emit (non-Latin keys, spaces, or punctuation
# when ``derive_display_name`` falls back or a path is excluded/legacy) so
# re-saving scanned events succeeds. Reject ``}``, ``"``, ``\``, C0 control
# chars (U+0000-U+001F), and empty ``${}`` because tokens are spliced verbatim
# after ``json.loads``/``json.dumps`` and would otherwise produce invalid JSON.
_JSON_TEMPLATE_TOKEN_NAME_PATTERN = re.compile(r'^[^"\\}\x00-\x1f]+$')
_JSON_TEMPLATE_VALUE_PATTERN = re.compile(r'"\$\{[^"\\}\x00-\x1f]+\}"|\$\{[^"\\}\x00-\x1f]+\}')


def _normalize_json_template_value(field: FieldDefinition, value: str) -> str:
    """Validate and format JSON while preserving ``${variable}`` template values.

    Templates may occupy a complete JSON value (quoted or unquoted). Replaces
    them with unique sentinels for ``json.loads`` validation and restores the
    original tokens during serialization.
    """
    tokens = [match.group(1) for match in _TEMPLATE_TOKEN_PATTERN.finditer(value)]
    if any(not _JSON_TEMPLATE_TOKEN_NAME_PATTERN.fullmatch(token) for token in tokens):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Field '{field.display_name}' has an invalid variable token; "
                "a ${...} token must name a variable and cannot contain a "
                "quote, a backslash or a control character"
            ),
        )

    placeholders: dict[str, str] = {}

    def _stash(match: re.Match[str]) -> str:
        sentinel = f"__TRIPL_JSON_TEMPLATE_{uuid.uuid4().hex}__"
        while sentinel in value or sentinel in placeholders:
            sentinel = f"__TRIPL_JSON_TEMPLATE_{uuid.uuid4().hex}__"
        placeholders[sentinel] = match.group(0)
        return f'"{sentinel}"'

    def _reject_nonstandard_constant(constant: str) -> None:
        raise ValueError(f"{constant} is not valid JSON")

    def _has_template_key(node: object) -> bool:
        if isinstance(node, list):
            return any(_has_template_key(item) for item in node)
        if isinstance(node, dict):
            return any(key in placeholders or _has_template_key(item) for key, item in node.items())
        return False

    try:
        safe_value = _JSON_TEMPLATE_VALUE_PATTERN.sub(_stash, value)
        if len(placeholders) != len(tokens):
            raise ValueError("Variable templates must occupy a complete JSON value")
        parsed = json.loads(safe_value, parse_constant=_reject_nonstandard_constant)
        if _has_template_key(parsed):
            raise ValueError("Variable templates cannot be JSON object keys")
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Field '{field.display_name}' must contain valid JSON: {exc}",
        ) from exc

    def _dump(node: object) -> str:
        if isinstance(node, str):
            return placeholders.get(node, json.dumps(node, ensure_ascii=False))
        if isinstance(node, list):
            return "[" + ", ".join(_dump(item) for item in node) + "]"
        if isinstance(node, dict):
            return (
                "{"
                + ", ".join(
                    f"{json.dumps(key, ensure_ascii=False)}: {_dump(item)}"
                    for key, item in node.items()
                )
                + "}"
            )
        return json.dumps(node, ensure_ascii=False, allow_nan=False)

    try:
        return _dump(parsed)
    except RecursionError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Field '{field.display_name}' must contain valid JSON: nesting is too deep",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Field '{field.display_name}' must contain valid JSON: {exc}",
        ) from exc


async def _commit_plan_write(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    slug: str,
    is_main: bool,
) -> None:
    """Finish an event write: reindex, commit, then the after-commit side effects.

    The search index is rebuilt inside the write's own transaction, so a failing
    reindex rolls both back, and the embedding refresh is queued there too.
    """
    await session.flush()
    await reindex_project_branch(session, project_id=project_id, branch_id=branch_id, slug=slug)
    if is_main:
        await cache.delete_prefix(cache.prefix_projects())


async def _attach_template_warnings(session: AsyncSession, event: Event) -> None:
    """Attach advisory warnings for complete template tokens unknown in the event branch.

    Three columns, not the mapped ``Variable``: this runs on every event create
    and PATCH over every variable of the branch.
    """
    result = await session.execute(
        select(Variable.name, Variable.source_name, Variable.bindings).where(
            Variable.project_id == event.project_id,
            Variable.branch_id == event.branch_id,
        )
    )
    known_tokens = {
        token
        for name, source_name, bindings in result.all()
        for token in (name, source_name, *(bindings or []))
        if token
    }
    unknown_tokens = {
        match.group(1)
        for value in [
            *(field_value.value for field_value in event.field_values),
            *(meta_value.value for meta_value in event.meta_values),
        ]
        for match in _TEMPLATE_TOKEN_PATTERN.finditer(value)
        if match.group(1) not in known_tokens
    }
    event.warnings = [f"Unknown property token: ${{{token}}}" for token in sorted(unknown_tokens)]  # type: ignore[attr-defined]


def _record_changes(
    session: AsyncSession,
    *,
    event: Event,
    old_values: dict[str, object],
    new_values: dict[str, object],
    user_id: uuid.UUID | None,
) -> None:
    for field, new_val in new_values.items():
        old_val = old_values.get(field)
        old_str = str(old_val) if old_val is not None else None
        new_str = str(new_val) if new_val is not None else None
        if old_str != new_str:
            session.add(
                create_event_change(
                    event_id=event.id,
                    user_id=user_id,
                    field=field,
                    old_value=old_str,
                    new_value=new_str,
                )
            )


def _record_list_change(
    session: AsyncSession,
    *,
    event: Event,
    field: str,
    old: Sequence[str],
    new: Sequence[str],
    user_id: uuid.UUID | None,
) -> None:
    """One history row for a list-valued attribute (tags), joined for reading."""
    if sorted(old) == sorted(new):
        return
    session.add(
        create_event_change(
            event_id=event.id,
            user_id=user_id,
            field=field,
            old_value=", ".join(sorted(old)) or None,
            new_value=", ".join(sorted(new)) or None,
        )
    )


def _record_keyed_changes(
    session: AsyncSession,
    *,
    event: Event,
    prefix: str,
    names: Mapping[uuid.UUID, str],
    old: Mapping[uuid.UUID, str],
    new: Mapping[uuid.UUID, str],
    user_id: uuid.UUID | None,
) -> None:
    """Record one history row per changed field or meta value.

    Keys rows as ``field:<name>`` or ``meta:<name>``.
    """
    for definition_id in sorted(set(old) | set(new), key=lambda key: names.get(key, "")):
        before = old.get(definition_id)
        after = new.get(definition_id)
        if before == after:
            continue
        session.add(
            create_event_change(
                event_id=event.id,
                user_id=user_id,
                field=f"{prefix}:{names.get(definition_id, str(definition_id))}",
                old_value=before,
                new_value=after,
            )
        )


async def _load_meta_field_definitions(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    meta_field_definition_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, tuple[str | None, bool, str]]:
    """Link template, allow-multiple and name per meta field, ON THIS BRANCH.

    Split out from :func:`_normalize_meta_values_against` so the bulk paste can
    load every definition it references in one query and then refuse a bad item
    without touching the database again — see ``_create_many``.
    """
    wanted = set(meta_field_definition_ids)
    if not wanted:
        return {}
    rows = await session.execute(
        select(
            MetaFieldDefinition.id,
            MetaFieldDefinition.link_template,
            MetaFieldDefinition.allow_multiple,
            MetaFieldDefinition.name,
        ).where(
            MetaFieldDefinition.id.in_(wanted),
            MetaFieldDefinition.project_id == project_id,
            MetaFieldDefinition.branch_id == branch_id,
        )
    )
    return {
        definition_id: (template, allow_multiple, name)
        for definition_id, template, allow_multiple, name in rows.all()
    }


def _normalize_meta_values_against(
    definitions: Mapping[uuid.UUID, tuple[str | None, bool, str]],
    meta_values: Sequence[EventMetaValueIn],
) -> list[EventMetaValueIn]:
    """Strip matching ``link_template`` wrappers and validate branch meta values.

    A branch copies each meta field under a new id. An id from another branch gets
    422, because once stored it blocks branch creation or the merge. The byte limit
    applies to the stripped value, which is what the unique index stores.
    """
    if not meta_values:
        return list(meta_values)
    out_of_scope = sorted(
        {mv.meta_field_definition_id for mv in meta_values} - definitions.keys(), key=str
    )
    if out_of_scope:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Meta field {out_of_scope[0]} is not on this project's branch; "
                "read the meta fields with the same ?branch= this event is written to"
            ),
        )
    out: list[EventMetaValueIn] = []
    # Enforce single-value fields here because the unique constraint keys on value.
    seen: dict[uuid.UUID, set[str]] = {}
    for mv in meta_values:
        template, allow_multiple, name = definitions[mv.meta_field_definition_id]
        stripped = strip_link_template(template or "", mv.value)
        weight = len(stripped.encode("utf-8"))
        if weight > META_VALUE_MAX_BYTES:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Meta field '{name}' would store {weight} bytes; the stored value is "
                    f"part of a unique index and cannot exceed {META_VALUE_MAX_BYTES} bytes"
                ),
            )
        already = seen.setdefault(mv.meta_field_definition_id, set())
        if already and not allow_multiple:
            raise HTTPException(
                status_code=422,
                detail=f"Meta field '{name}' holds one value; enable Allow multiple for more",
            )
        # An exact repeat is the same fact twice, not a second value — and it
        # would collide on uq_event_meta_value_event_meta_value.
        if stripped in already:
            continue
        already.add(stripped)
        out.append(mv if stripped == mv.value else mv.model_copy(update={"value": stripped}))
    return out


async def _normalize_meta_values(
    session: AsyncSession,
    meta_values: Sequence[EventMetaValueIn],
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
) -> list[EventMetaValueIn]:
    """The one-event shape of :func:`_normalize_meta_values_against`.

    Used by the update; a create loads once for the whole batch instead.
    """
    if not meta_values:
        return list(meta_values)
    definitions = await _load_meta_field_definitions(
        session,
        project_id=project_id,
        branch_id=branch_id,
        meta_field_definition_ids={mv.meta_field_definition_id for mv in meta_values},
    )
    return _normalize_meta_values_against(definitions, meta_values)


def _meta_by_definition(pairs: Iterable[tuple[uuid.UUID, str]]) -> dict[uuid.UUID, str]:
    """One activity-log line per meta field, its values joined.

    The log is keyed by field, so a multi-valued field would otherwise have its
    entries overwrite each other under one key and report the last one as the
    whole change. "PROJ-4770, PROJ-5012" is what actually happened.
    """
    grouped: dict[uuid.UUID, list[str]] = {}
    for definition_id, value in pairs:
        grouped.setdefault(definition_id, []).append(value)
    return {definition_id: ", ".join(values) for definition_id, values in grouped.items()}


def strip_link_template(template: str, value: str) -> str:
    """``value`` with the template's fixed text removed when it wraps it exactly."""
    if "${value}" not in template:
        return value
    prefix, suffix = template.split("${value}", 1)
    text = value.strip()
    if (
        prefix
        and text.startswith(prefix)
        and text.endswith(suffix)
        and len(text) > len(prefix) + len(suffix)
    ):
        return text[len(prefix) : len(text) - len(suffix)] if suffix else text[len(prefix) :]
    return value


async def _definition_names(
    session: AsyncSession,
    model: type[FieldDefinition] | type[MetaFieldDefinition],
    ids: set[uuid.UUID],
) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = (await session.execute(select(model.id, model.name).where(model.id.in_(ids)))).all()
    return {row_id: name for row_id, name in rows}


def _authored_after_edit(before: tuple[str, bool] | None, value: str) -> bool:
    """Authored when typed or changed; otherwise whatever the row already said."""
    if before is None:
        return True
    previous_value, was_authored = before
    return True if previous_value != value else was_authored


async def _validate_field_values(
    session: AsyncSession,
    event_type_id: uuid.UUID,
    field_values: list[EventFieldValueIn],
) -> list[EventFieldValueIn]:
    result = await session.execute(
        select(FieldDefinition).where(FieldDefinition.event_type_id == event_type_id)
    )
    field_defs = {fd.id: fd for fd in result.scalars().all()}

    return _check_and_normalize_field_values(field_defs, field_values)


def _check_and_normalize_field_values(
    field_defs: dict[uuid.UUID, FieldDefinition],
    field_values: list[EventFieldValueIn],
    *,
    enforce_required: bool = True,
) -> list[EventFieldValueIn]:
    """Validate field values and normalize JSON templates against ``field_defs``.

    Shared with ``_create_many``. ``enforce_required=False`` is for
    ``scan_identity`` creates (shadow accept), which carry no field values;
    unknown field definitions are still rejected and JSON values normalized.
    """
    provided_ids = {fv.field_definition_id for fv in field_values}
    for fd_id, fd in field_defs.items():
        if enforce_required and fd.is_required and fd_id not in provided_ids:
            raise HTTPException(status_code=422, detail=f"Required field '{fd.name}' is missing")
    normalized_values: list[EventFieldValueIn] = []
    seen_ids: set[uuid.UUID] = set()
    for fv in field_values:
        if fv.field_definition_id in seen_ids:
            raise HTTPException(
                status_code=422,
                detail=f"Field definition {fv.field_definition_id} is given more than once",
            )
        seen_ids.add(fv.field_definition_id)
        if fv.field_definition_id not in field_defs:
            raise HTTPException(
                status_code=422, detail=f"Field definition {fv.field_definition_id} not found"
            )
        field = field_defs[fv.field_definition_id]
        normalized_values.append(
            fv.model_copy(
                update={
                    "value": _normalize_json_template_value(field, fv.value)
                    if field.field_type == "json"
                    else fv.value
                }
            )
        )
    return normalized_values


async def _event_type_ids_in_branch(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    event_type_ids: Iterable[uuid.UUID],
) -> set[uuid.UUID]:
    """Return which ``event_type_ids`` belong to ``(project_id, branch_id)``.

    A branch event holding main's type id takes main's ``uq_event_scan_identity``
    key, so ``insert_event_claiming_identity`` returns the branch row and the scan
    writes main's data to it. The merge refuses such an event with 409.
    """
    wanted = set(event_type_ids)
    if not wanted:
        return set()
    rows = await session.execute(
        select(EventType.id).where(
            EventType.id.in_(wanted),
            EventType.project_id == project_id,
            EventType.branch_id == branch_id,
        )
    )
    return set(rows.scalars().all())


def _event_type_out_of_branch_detail(event_type_id: uuid.UUID) -> str:
    """The 422 a create answers with, naming the fix as well as the fault."""
    return (
        f"Event type {event_type_id} is not on this project's branch; "
        "read the event types with the same ?branch= this event is written to"
    )


def _twin_reads_for_branch_rows(
    *, project_id: uuid.UUID, main_branch_id: uuid.UUID
) -> tuple[ColumnElement[datetime | None], ColumnElement[uuid.UUID]]:
    """Return ``(twin_last_seen, metric_event_id)`` subqueries for branch rows.

    Both must pick the same main twin as ``main_counterparts`` (``origin_id``, else
    lowest id by type name and scan identity), or filters and sorting disagree with
    the ``last_seen_at`` shown. A join would inflate ``COUNT`` on duplicate twins.
    """
    twin = aliased(Event)
    twin_type = aliased(EventType)
    branch_type_name = (
        select(EventType.name)
        .where(EventType.id == Event.event_type_id)
        .correlate(Event)
        .scalar_subquery()
    )

    def read_on_twin[T](column: InstrumentedAttribute[T]) -> ScalarSelect[T]:
        return (
            select(column)
            .select_from(twin)
            .join(twin_type, twin_type.id == twin.event_type_id)
            .where(
                twin.project_id == project_id,
                twin.branch_id == main_branch_id,
                or_(
                    twin.id == Event.origin_id,
                    and_(
                        ~has_live_origin(main_branch_id),
                        twin_type.name == branch_type_name,
                        scan_identity_column(twin) == scan_identity_column(),
                    ),
                ),
            )
            .order_by(twin.id.asc())
            .limit(1)
            .correlate(Event)
            .scalar_subquery()
        )

    # Falls back to the row's own id so the expression is also correct for a row
    # that exists only on this branch — it has no twin, and no metrics.
    return read_on_twin(twin.last_seen_at), func.coalesce(read_on_twin(twin.id), Event.id)


def _stored_value_condition(
    definitions: Sequence[Row[uuid.UUID, str]],
    *,
    event_id: InstrumentedAttribute[uuid.UUID],
    definition_id: InstrumentedAttribute[uuid.UUID],
    value: InstrumentedAttribute[str],
    wanted: str,
) -> ColumnElement[bool]:
    """Events storing ``wanted`` under one of ``definitions``; none match without any.

    ``definitions`` are the ``(id, field_type)`` rows one filter name resolved
    to. An enum or boolean value is matched whole, any other as a substring.
    """
    if not definitions:
        return false()
    exact = [row_id for row_id, kind in definitions if enum_text(kind) in {"enum", "boolean"}]
    substring = [row_id for row_id, _kind in definitions if row_id not in exact]
    return Event.id.in_(
        select(event_id)
        .where(
            or_(
                and_(definition_id.in_(exact), value == wanted),
                and_(definition_id.in_(substring), value.icontains(wanted, autoescape=True)),
            )
        )
        .correlate(None)
    )


async def list_events(  # noqa: C901
    session: AsyncSession,
    slug: str,
    event_type_id: uuid.UUID | None = None,
    search: str | None = None,
    status: list[str] | None = None,
    tag: str | None = None,
    offset: int = 0,
    limit: int = 200,
    silent_since_days: int | None = None,
    field_value: str | None = None,
    meta_value: str | None = None,
    field_filters: Sequence[tuple[str, str]] | None = None,
    meta_filters: Sequence[tuple[str, str]] | None = None,
    reviewed: bool | None = None,
    has_open_questions: bool | None = None,
    branch_id: uuid.UUID | None = None,
    order_by: str = "catalog",
    property_ref: str | None = None,
    owner_id: uuid.UUID | None = None,
    unowned: bool = False,
    active_since_days: int | None = None,
    watched_by: uuid.UUID | None = None,
    watched: bool | None = None,
) -> tuple[list[Event], int]:
    project_id = await resolve_project_id(session, slug)
    requested_branch_id = branch_id
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    # Discussions, last seen and volume live on the main twin, so main's branch id
    # is needed before the query is built. Without a requested branch,
    # ``branch_id`` is already main's id and a second lookup is skipped.
    main_branch_id = (
        branch_id
        if requested_branch_id is None
        else await ensure_main_branch_id(session, project_id)
    )
    if order_by == "health" and branch_id != main_branch_id:
        # Health is scored on the main plan only: scans write facts only for main rows.
        raise HTTPException(status_code=400, detail=HEALTH_SORT_MAIN_ONLY)
    twin_last_seen: ColumnElement[datetime | None] | None = None
    # ``Event.id`` is an InstrumentedAttribute, the subquery below a plain
    # ColumnElement; both belong in this slot, so the annotation is the wider one.
    metric_event_id: ColumnElement[uuid.UUID] = Event.id.expression
    if branch_id != main_branch_id and (
        silent_since_days is not None or active_since_days is not None or order_by == "volume"
    ):
        twin_last_seen, metric_event_id = _twin_reads_for_branch_rows(
            project_id=project_id, main_branch_id=main_branch_id
        )
    conditions: list[ColumnElement[bool]] = [
        Event.project_id == project_id,
        Event.branch_id == branch_id,
    ]

    if event_type_id:
        conditions.append(Event.event_type_id == event_type_id)
    if search:
        # Plain substring filter on visible text columns so exact-match catalog
        # filtering works even when the search index is not built. Semantic
        # search lives in the global command palette only.
        search_clause = or_(
            Event.name.icontains(search, autoescape=True),
            Event.description.icontains(search, autoescape=True),
            Event.source_name.icontains(search, autoescape=True),
        )
        conditions.append(search_clause)
    if status:
        conditions.append(Event.status.in_(status))
    else:
        # Exclude archived events unless ``status`` explicitly asks for them so
        # UI, CLI, MCP, and API callers share one default view.
        conditions.append(Event.status != EventStatus.archived)
    if tag:
        # Case-fold both sides with ``func.lower`` so mixed-case stored tags
        # match lower-cased facets. Uses equality rather than ``ilike`` so
        # ``_`` and ``%`` stay literal, trading off ``ix_event_tag_name``.
        tag_filter = (
            select(EventTag.event_id)
            .where(func.lower(EventTag.name) == tag.strip().lower())
            .correlate(None)
        )
        conditions.append(Event.id.in_(tag_filter))
    if field_value:
        fv_filter = (
            select(EventFieldValue.event_id)
            .where(EventFieldValue.value.icontains(field_value, autoescape=True))
            .correlate(None)
        )
        conditions.append(Event.id.in_(fv_filter))
    if meta_value:
        mv_filter = (
            select(EventMetaValue.event_id)
            .where(EventMetaValue.value.icontains(meta_value, autoescape=True))
            .correlate(None)
        )
        conditions.append(Event.id.in_(mv_filter))
    for field_name, wanted in field_filters or ():
        defs_stmt = (
            select(FieldDefinition.id, FieldDefinition.field_type)
            .join(EventType, EventType.id == FieldDefinition.event_type_id)
            .where(
                EventType.project_id == project_id,
                EventType.branch_id == branch_id,
                FieldDefinition.name == field_name,
            )
        )
        if event_type_id:
            defs_stmt = defs_stmt.where(EventType.id == event_type_id)
        conditions.append(
            _stored_value_condition(
                (await session.execute(defs_stmt)).all(),
                event_id=EventFieldValue.event_id,
                definition_id=EventFieldValue.field_definition_id,
                value=EventFieldValue.value,
                wanted=wanted,
            )
        )
    for meta_name, wanted in meta_filters or ():
        meta_rows = await session.execute(
            select(MetaFieldDefinition.id, MetaFieldDefinition.field_type).where(
                MetaFieldDefinition.project_id == project_id,
                MetaFieldDefinition.branch_id == branch_id,
                MetaFieldDefinition.name == meta_name,
            )
        )
        conditions.append(
            _stored_value_condition(
                meta_rows.all(),
                event_id=EventMetaValue.event_id,
                definition_id=EventMetaValue.meta_field_definition_id,
                value=EventMetaValue.value,
                wanted=wanted,
            )
        )
    if property_ref:
        # Match events whose property list carries the property, independent of
        # whether a field template mentions ``${name}``.
        property_filter = property_event_ids(project_id, branch_id, property_ref.strip())
        conditions.append(Event.id.in_(property_filter))
    if owner_id is not None:
        # The event's own owner, the person the event page names: "events I
        # own" for a caller who asked for ``owner=me``.
        conditions.append(Event.owner_id == owner_id)
    if unowned:
        # "Nobody owns it yet": the review queue's ready filter, next to the
        # traffic filter, for events that are live in the product but unassigned.
        conditions.append(Event.owner_id.is_(None))
    if watched is not None and watched_by is not None:
        # Events this person watches and has not muted. A subscription is
        # kept under the event's main row, so a branch copy matches through
        # the main row it was made from.
        watched_ids = (
            select(Subscription.entity_id)
            .where(
                Subscription.project_id == project_id,
                Subscription.user_id == watched_by,
                Subscription.entity_type == SubscriptionEntityType.event.value,
                Subscription.muted.is_(False),
            )
            .correlate(None)
        )
        # Spelled out for False: a plain NOT over ``origin_id IN (...)`` is
        # NULL for an event that has no origin, which would drop it.
        watched_clause = (
            or_(Event.id.in_(watched_ids), Event.origin_id.in_(watched_ids))
            if watched
            else and_(
                Event.id.not_in(watched_ids),
                or_(Event.origin_id.is_(None), Event.origin_id.not_in(watched_ids)),
            )
        )
        conditions.append(watched_clause)
    if reviewed is not None:
        # Independent of ``status``: filters by the review flag itself.
        conditions.append(Event.reviewed.is_(reviewed))
    if has_open_questions is not None:
        # Resolved to a set of ids rather than a join: the discussion hangs on the
        # event's main twin, and ``events_with_open_questions`` owns the pairing
        # (``origin_id`` first, then event type name and scan identity). The set
        # is bounded by the number of unanswered questions, not by the catalog.
        open_ids = await events_with_open_questions(
            session,
            project_id=project_id,
            branch_id=branch_id,
            main_branch_id=main_branch_id,
        )
        questions_clause = (
            Event.id.in_(open_ids) if has_open_questions else Event.id.not_in(open_ids)
        )
        conditions.append(questions_clause)
    for days, want_silent in ((silent_since_days, True), (active_since_days, False)):
        if days is None or days < 0:
            continue
        cutoff = datetime.now(UTC) - timedelta(days=days)
        silent_clause = or_(Event.last_seen_at.is_(None), Event.last_seen_at < cutoff)
        if twin_last_seen is not None:
            # Silent on the row AND on its twin — which is "max(own, twin) is
            # older than the cutoff", spelled as a conjunction because SQLite
            # has no ``GREATEST``. The copy's own stamp still counts: it is the
            # twin's value frozen at deep-copy time, so it can only be older,
            # never newer, and dropping it would change nothing but say less.
            silent_clause = and_(
                silent_clause, or_(twin_last_seen.is_(None), twin_last_seen < cutoff)
            )
        # "Has traffic" is the exact complement of "silent": the clause is
        # never NULL (the IS NULL arm answers for a missing stamp), so NOT is safe.
        clause = silent_clause if want_silent else not_(silent_clause)
        conditions.append(clause)

    # Skip the selectin load for Event.event_type — the list response schema
    # ships only event_type_id, and the client already has EventTypes cached.
    query = select(Event).where(*conditions).options(noload(Event.event_type))
    total = await session.scalar(select(func.count(Event.id)).where(*conditions)) or 0
    if order_by == "volume":
        # Rank by 24h ``EventMetric.count`` sum on ``metric_event_id`` (main
        # twin on branches, since scans write metrics only on main). ``COALESCE``
        # puts zero-volume rows last with ``Event.id`` tiebreak; correlated per
        # row because ``metric_event_id`` is a per-row expression and keeps sums
        # scoped to this project.
        cutoff = datetime.now(UTC) - timedelta(hours=24)
        volume = (
            select(func.coalesce(func.sum(EventMetric.count), 0))
            .where(EventMetric.event_id == metric_event_id, EventMetric.bucket >= cutoff)
            .correlate(Event)
            .scalar_subquery()
        )
        ordered_query = query.order_by(volume.desc(), Event.id.asc())
    else:
        ordered_query = query.order_by(
            Event.order.asc(),
            Event.created_at.desc(),
            Event.id.asc(),
        )
    if order_by == "health":
        # Least healthy first: scored over the whole filtered set, then paged.
        events = await order_page_by_health(session, project_id, query, offset, limit)
    else:
        result = await session.execute(ordered_query.offset(offset).limit(limit))
        events = list(result.scalars().all())

    # Project SchemaDrift counts (per event_type) onto each event so the API
    # ships drift signal alongside the catalog row without an extra round-trip.
    event_type_ids = list({event.event_type_id for event in events})
    drift_counts = await get_drift_counts_by_event_type(session, project_id, event_type_ids)
    for event in events:
        event.drift_count = drift_counts.get(event.event_type_id, 0)  # type: ignore[attr-defined]

    # Project alert-rule coverage onto each row so the catalog's Monitor column
    # reflects whether an event is watched (has a rule) — the same identity-based
    # coverage the live pipeline uses — not merely whether it is firing.
    coverage_rules = await _load_event_coverage_rules(session, project_id)
    for event in events:
        event.monitored = any(  # type: ignore[attr-defined]
            rule_covers_event(
                rule,
                event_id=event.id,
                event_type_id=event.event_type_id,
            )
            for rule in coverage_rules
        )

    # Unanswered questions per row, read through to the main twin the way every
    # other borrowed signal on a branch copy is. Shipped with the catalog row so
    # the filter has something visible to agree with — a filter whose result the
    # list cannot explain reads as a bug.
    question_counts = await open_question_counts(session, project_id=project_id, events=events)
    for event in events:
        event.open_question_count = question_counts.get(event.id, 0)  # type: ignore[attr-defined]

    await attach_event_field_variable_values(session, events)
    await attach_main_last_seen(session, project_id=project_id, events=events)
    await attach_list_warnings(session, project_id=project_id, events=events)
    return events, total


async def _load_event_coverage_rules(
    session: AsyncSession, project_id: uuid.UUID
) -> list[AlertRule]:
    """Load enabled, event-scoped alert rules under enabled destinations.

    ``AlertRule.filters`` loads via ``selectin``, keeping coverage checks to
    two bounded queries regardless of page size.
    """
    result = await session.execute(
        select(AlertRule)
        .join(AlertDestination, AlertDestination.id == AlertRule.destination_id)
        .where(
            AlertDestination.project_id == project_id,
            AlertDestination.enabled.is_(True),
            AlertRule.enabled.is_(True),
            AlertRule.include_events.is_(True),
        )
    )
    return list(result.scalars().unique().all())


async def _get_next_event_order(
    session: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID
) -> int:
    max_order = await session.scalar(
        select(func.max(Event.order)).where(
            Event.project_id == project_id, Event.branch_id == branch_id
        )
    )
    return int(max_order or 0) + 1 if max_order is not None else 0


async def list_tags(
    session: AsyncSession, slug: str, branch_id: uuid.UUID | None = None
) -> list[str]:
    """Return distinct lower-cased tag names on this branch.

    Case-folded to match ``list_events``'s ``?tag=`` filter so mixed-case
    stored tags collapse into one facet entry.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    lowered = func.lower(EventTag.name)
    result = await session.execute(
        select(lowered)
        .join(Event, EventTag.event_id == Event.id)
        .where(Event.project_id == project_id, Event.branch_id == branch_id)
        .distinct()
        .order_by(lowered)
    )
    return list(result.scalars().all())


async def get_event(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
    *,
    strict_branch: bool = True,
) -> Event:
    """Fetch one event by id in ``slug``.

    Write paths keep the default ``strict_branch=True`` so cross-branch ids raise 404.
    Read routes pass ``False`` so direct event links resolve across branches
    and return the event's own ``branch_id``.
    """
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    result = await session.execute(
        select(Event).where(
            Event.id == event_id,
            Event.project_id == project_id,
            Event.branch_id == branch_id,
        )
    )
    event = result.scalar_one_or_none()
    if event is None and not strict_branch:
        event = (
            await session.execute(
                select(Event).where(Event.id == event_id, Event.project_id == project_id)
            )
        ).scalar_one_or_none()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    await attach_event_field_variable_values(session, [event])
    await attach_event_field_observations(session, project_id=project_id, events=[event])
    await attach_main_last_seen(session, project_id=project_id, events=[event])
    await _attach_first_seen(session, project_id=project_id, event=event)
    await attach_event_findings(session, project_id=project_id, event=event)
    return event


async def _attach_first_seen(session: AsyncSession, *, project_id: uuid.UUID, event: Event) -> None:
    """Attach ``first_seen_at`` from ``metrics_row_for`` (main twin on branches).

    Falls back to ``MIN(EventMetric.bucket)`` where ``count > 0`` if unstamped.
    Uses ``set_committed_value`` so a later flush on a write path does not
    persist the twin's timestamp onto a branch row.
    """
    row = await metrics_row_for(session, project_id=project_id, event=event)
    first_seen = row.first_seen_at
    if first_seen is None:
        first_seen = await session.scalar(
            select(func.min(EventMetric.bucket)).where(
                EventMetric.event_id == row.id, EventMetric.count > 0
            )
        )
    if first_seen != event.first_seen_at:
        set_committed_value(event, "first_seen_at", first_seen)
    # The same twin, named: a branch page's "View main plan" opens this event on
    # main instead of main's event list. None on main and for an event
    # created on the branch that main has no counterpart of.
    event.main_event_id = row.id if row.id != event.id else None  # type: ignore[attr-defined]


async def _resolve_event_name_format(
    session: AsyncSession,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
) -> str | None:
    """Return the governing scan ``event_name_format`` for ``event_type_id``, if any.

    ``load_governing_scan_configs`` decides which scans are in scope, and the
    schema-drift guard uses it too. ``governing_name_format`` picks the winner,
    and the event-type listing uses it too, so the form and create agree.
    """
    rows = await load_governing_scan_configs(
        session, project_id=project_id, event_type_id=event_type_id
    )
    return governing_name_format(rows)


def apply_scan_name_format(
    *,
    name_format: str,
    field_names: Mapping[uuid.UUID, str],
    field_values: Sequence[EventFieldValueIn],
) -> str:
    """Render ``name_format`` from ``field_values``, or raise 422 naming missing keys.

    Pure helper so bulk creates resolve formats and field names once per event
    type rather than querying per item.
    """
    values_by_field = {
        field_names[fv.field_definition_id]: fv.value
        for fv in field_values
        if fv.field_definition_id in field_names and fv.value
    }
    resolved = resolve_dotted_keys(name_format, values_by_field)
    generated, missing = apply_name_format(name_format, resolved)
    if missing:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Event name is generated by the scan rule '{name_format}'; "
                f"fill field values for: {', '.join(sorted(set(missing)))}"
            ),
        )
    return generated


async def _identities_already_held(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    wanted: Sequence[tuple[uuid.UUID, str]],
) -> dict[tuple[uuid.UUID, str], Event]:
    """Map each held ``(event_type_id, identity)`` pair on this branch to its event.

    The identity is ``source_name``, or ``name`` when that is NULL or empty: a scan
    adopts such a row by name. ``uq_event_scan_identity`` stops concurrent
    ``source_name`` duplicates. Only this probe guards the name case.
    """
    if not wanted:
        return {}
    identities = {identity for _, identity in wanted}
    event_type_ids = {event_type_id for event_type_id, _ in wanted}
    rows = (
        (
            await session.execute(
                select(Event)
                .where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    Event.event_type_id.in_(event_type_ids),
                    scan_identity_column().in_(identities),
                )
                .options(
                    noload(Event.event_type),
                    noload(Event.field_values),
                    noload(Event.meta_values),
                    noload(Event.tags),
                )
            )
        )
        .scalars()
        .all()
    )
    held: dict[tuple[uuid.UUID, str], Event] = {}
    for row in rows:
        held.setdefault((row.event_type_id, row.source_name or row.name), row)
    return held


async def identity_holders(
    session: AsyncSession,
    slug: str,
    *,
    event_type_id: uuid.UUID,
    names: Sequence[str],
    branch_id: uuid.UUID | None,
) -> EventIdentityHoldersResponse:
    """Return which ``names`` are already held for ``event_type_id`` on this branch.

    Uses ``_identities_already_held`` in one query so authoring forms match
    create semantics (409 on rule-governed types, advisory warning elsewhere).
    """
    project_id = await resolve_project_id(session, slug)
    resolved_branch_id = await resolve_branch_id(session, project_id, branch_id)
    wanted = list(dict.fromkeys(name for name in names if name))
    held = await _identities_already_held(
        session,
        project_id=project_id,
        branch_id=resolved_branch_id,
        wanted=[(event_type_id, name) for name in wanted],
    )
    items = [
        EventIdentityHolder(
            identity=name,
            event_id=event.id,
            name=event.name,
            source_name=event.source_name,
        )
        for name in wanted
        if (event := held.get((event_type_id, name))) is not None
    ]
    return EventIdentityHoldersResponse(items=items)


def _scan_identity_conflict_detail(*, identity: str, existing: Event) -> str:
    """Build the 409 conflict message for a duplicate scan identity.

    Used both on the pre-insert probe (which names the holder and covers the
    NULL ``source_name`` arm) and after catching ``uq_event_scan_identity`` on
    concurrent inserts.
    """
    return (
        f"An event already answers to the scan identity '{identity}' in this event type: "
        f"'{existing.name}' ({existing.id}). A scan matches one event per identity, so a "
        "second one would never receive volumes, last-seen times or observed values. "
        "Open the existing event instead, or change the field values the name is built from."
    )


def _item_prefix(index: int, total: int | None) -> str:
    """Which item of a paste a refusal is about; nothing for a lone create."""
    return "" if total is None else f"Event {index + 1} of {total}: "


async def _guard_scan_identities(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    claimed: Mapping[tuple[uuid.UUID, str], int],
    total: int | None,
) -> None:
    """Raise 409 if any claimed ``(event_type_id, identity)`` is already held.

    Iterates ``claimed`` in insertion order so bulk creates report the lowest
    item index that collides first.
    """
    held = await _identities_already_held(
        session, project_id=project_id, branch_id=branch_id, wanted=list(claimed)
    )
    for key, index in claimed.items():
        existing = held.get(key)
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail=_item_prefix(index, total)
                + _scan_identity_conflict_detail(identity=key[1], existing=existing),
            )


async def _reserved_breakdown_columns_by_type(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_ids: Sequence[uuid.UUID],
) -> dict[uuid.UUID, set[str]]:
    """Return reserved breakdown columns per event type in one query.

    Only ``app_version_column`` is reserved: it has its own collection path and
    would be collected twice. A scan with no ``event_type_id`` reserves it for
    every type. ``platform_column`` is allowed: the collector deduplicates it.
    """
    wanted = list(dict.fromkeys(event_type_ids))
    if not wanted:
        return {}
    rows = (
        await session.execute(
            select(ScanConfig.event_type_id, ScanConfig.app_version_column).where(
                ScanConfig.project_id == project_id,
                ScanConfig.app_version_column.is_not(None),
                or_(
                    ScanConfig.event_type_id.in_(wanted),
                    ScanConfig.event_type_id.is_(None),
                ),
            )
        )
    ).all()
    reserved: dict[uuid.UUID, set[str]] = {event_type_id: set() for event_type_id in wanted}
    for bound_event_type_id, column in rows:
        name = (column or "").strip()
        if not name:
            continue
        if bound_event_type_id is None:
            for columns in reserved.values():
                columns.add(name)
        elif bound_event_type_id in reserved:
            reserved[bound_event_type_id].add(name)
    return reserved


def _breakdown_column_conflict_detail(clashing: Sequence[str]) -> str:
    """Build the 422 message for reserved event breakdown columns.

    Rendered verbatim by the UI, so plurals are spelled out explicitly.
    """
    named = ", ".join(f"'{column}'" for column in clashing)
    one = len(clashing) == 1
    noun = "Metric breakdown column" if one else "Metric breakdown columns"
    subject = "is the app version column" if one else "are the app version columns"
    pronoun = "it" if one else "them"
    return (
        f"{noun} {named} {subject} of a scan that collects this event type. App "
        "versions are collected as their own series already, so listing the "
        f"column here would collect it twice. Remove {pronoun} — the version "
        "breakdown stays available without it."
    )


def _clashing_breakdown_columns(columns: Sequence[str] | None, reserved: set[str]) -> list[str]:
    """The listed columns that are reserved, in the order the caller listed them."""
    if not columns or not reserved:
        return []
    return [column for column in dict.fromkeys(columns) if column in reserved]


async def _guard_event_breakdown_columns(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
    columns: Sequence[str] | None,
) -> None:
    """Refuse a breakdown column the collector would have to skip."""
    if not columns:
        return
    reserved = await _reserved_breakdown_columns_by_type(
        session, project_id=project_id, event_type_ids=[event_type_id]
    )
    clashing = _clashing_breakdown_columns(columns, reserved.get(event_type_id, set()))
    if clashing:
        raise HTTPException(
            status_code=422,
            detail=_breakdown_column_conflict_detail(clashing),
        )


async def create_event(
    session: AsyncSession,
    slug: str,
    data: EventCreate,
    branch_id: uuid.UUID | None = None,
    *,
    scan_identity: str | None = None,
    user_id: uuid.UUID | None = None,
) -> Event:
    """Author one event via ``_create_many``.

    Passing ``scan_identity`` (``accept_shadow_event``) skips ``event_name_format``
    generation, keeps ``data.name`` as display name, and disables required-field
    checks in ``_check_and_normalize_field_values`` (candidates lack fields).
    """
    [event] = await _create_many(
        session, slug, [data], branch_id, user_id=user_id, scan_identity=scan_identity
    )
    await session.refresh(event)
    await attach_event_field_variable_values(session, [event])
    await _attach_template_warnings(session, event)
    # Only when the RULE overrode the caller. On the ``scan_identity`` path the
    # provided name is kept as the display name, so saying it was ignored would
    # be false — the two names differing there is the feature, not a collision.
    generated_name = event.source_name
    if scan_identity is None and generated_name and data.name and data.name != generated_name:
        event.warnings = [  # type: ignore[attr-defined]
            *event.warnings,  # type: ignore[attr-defined]
            f"Event name was generated from the scan rule: '{generated_name}'"
            f" (provided name '{data.name}' was ignored)",
        ]
    return event


async def _create_many(
    session: AsyncSession,
    slug: str,
    events_data: Sequence[EventCreate],
    branch_id: uuid.UUID | None,
    *,
    user_id: uuid.UUID | None,
    scan_identity: str | None = None,
    number_items: bool = False,
) -> list[Event]:
    """Validate, insert, index, and commit authored events in one batched path.

    All validation runs before inserting any row; ``number_items`` prefixes
    errors with ``Event N of M``. ``scan_identity`` applies to single-item creates.
    """
    total = len(events_data) if number_items else None
    is_main = branch_id is None
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    await require_project_member_owners(session, project_id, [d.owner_id for d in events_data])

    unique_event_type_ids = {data.event_type_id for data in events_data}
    # Refused first per item: a type on another branch has field definitions of
    # its own, so every later check would pass on it.
    event_type_ids_in_branch = await _event_type_ids_in_branch(
        session,
        project_id=project_id,
        branch_id=branch_id,
        event_type_ids=unique_event_type_ids,
    )
    meta_definitions = await _load_meta_field_definitions(
        session,
        project_id=project_id,
        branch_id=branch_id,
        meta_field_definition_ids={
            mv.meta_field_definition_id for data in events_data for mv in data.meta_values
        },
    )
    field_defs_by_type: dict[uuid.UUID, dict[uuid.UUID, FieldDefinition]] = {
        event_type_id: {} for event_type_id in unique_event_type_ids
    }
    result = await session.execute(
        select(FieldDefinition).where(FieldDefinition.event_type_id.in_(unique_event_type_ids))
    )
    for fd in result.scalars().all():
        field_defs_by_type.setdefault(fd.event_type_id, {})[fd.id] = fd

    name_formats: dict[uuid.UUID, str | None] = {
        event_type_id: await _resolve_event_name_format(session, project_id, event_type_id)
        for event_type_id in (unique_event_type_ids if scan_identity is None else ())
    }

    reserved_breakdown_columns = (
        await _reserved_breakdown_columns_by_type(
            session, project_id=project_id, event_type_ids=list(unique_event_type_ids)
        )
        if any(data.metric_breakdown_columns for data in events_data)
        else {}
    )

    normalized_values: list[list[EventFieldValueIn]] = []
    normalized_meta: list[list[EventMetaValueIn]] = []
    identities: list[str | None] = []
    claimed: dict[tuple[uuid.UUID, str], int] = {}
    for index, data in enumerate(events_data):
        defs = field_defs_by_type[data.event_type_id]
        name_format = name_formats.get(data.event_type_id)
        try:
            if data.event_type_id not in event_type_ids_in_branch:
                raise HTTPException(
                    status_code=422,
                    detail=_event_type_out_of_branch_detail(data.event_type_id),
                )
            clashing_columns = _clashing_breakdown_columns(
                data.metric_breakdown_columns,
                reserved_breakdown_columns.get(data.event_type_id, set()),
            )
            if clashing_columns:
                raise HTTPException(
                    status_code=422,
                    detail=_breakdown_column_conflict_detail(clashing_columns),
                )
            values = _check_and_normalize_field_values(
                defs, data.field_values, enforce_required=scan_identity is None
            )
            meta_values = _normalize_meta_values_against(meta_definitions, data.meta_values)
            identity = (
                apply_scan_name_format(
                    name_format=name_format,
                    field_names={fd_id: fd.name for fd_id, fd in defs.items()},
                    field_values=values,
                )
                if name_format
                else scan_identity
            )
        except HTTPException as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=f"{_item_prefix(index, total)}{exc.detail}",
            ) from exc
        if identity is not None:
            # The sibling is not in the database, so the batch query below cannot
            # see it; two items of one batch claiming one identity is exactly the
            # collision this endpoint would otherwise create in a single
            # transaction.
            key = (data.event_type_id, identity)
            first = claimed.get(key)
            if first is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Events {first + 1} and {index + 1} of {len(events_data)} both "
                        f"generate the scan identity '{identity}' from the same event "
                        "type's naming rule, so only one of them could ever receive "
                        "scan updates."
                    ),
                )
            claimed[key] = index
        normalized_values.append(values)
        normalized_meta.append(meta_values)
        identities.append(identity)

    await _guard_scan_identities(
        session,
        project_id=project_id,
        branch_id=branch_id,
        claimed=claimed,
        total=total,
    )

    # One SELECT max(order) instead of N — we assign consecutive orders ourselves.
    base_order = await _get_next_event_order(session, project_id, branch_id)

    events: list[Event] = []
    for i, data in enumerate(events_data):
        events.append(
            Event(
                project_id=project_id,
                branch_id=branch_id,
                event_type_id=data.event_type_id,
                name=data.name if scan_identity is not None else identities[i] or data.name,
                title=data.title.strip(),
                required_presence_threshold=data.required_presence_threshold,
                description=data.description,
                order=base_order + i,
                status=data.status,
                sunset_at=data.sunset_at,
                # The scan matches on source_name: stamping the identity is what
                # makes an authored event merge with its scanned counterpart.
                source_name=identities[i],
                owner_id=data.owner_id,
                reviewed=data.reviewed,
                metric_breakdown_columns=data.metric_breakdown_columns,
            )
        )
    # The probe above takes no lock, so a concurrent request can commit one of
    # these identities before the INSERT, and ``uq_event_scan_identity`` refuses
    # the loser. Probed again, it gets the same 409; with nothing held, some
    # other constraint refused the row. The root rollback expires every loaded
    # ORM row, so this arm reads plain values and the request only: touching an
    # expired attribute would be implicit IO (``MissingGreenlet``).
    try:
        session.add_all(events)
        await session.flush()
    except IntegrityError:
        await session.rollback()
        await _guard_scan_identities(
            session,
            project_id=project_id,
            branch_id=branch_id,
            claimed=claimed,
            total=total,
        )
        raise

    children: list[EventFieldValue | EventMetaValue | EventTag] = []
    for event, data, values, meta_values in zip(
        events, events_data, normalized_values, normalized_meta, strict=True
    ):
        for fv in values:
            children.append(
                EventFieldValue(
                    event_id=event.id,
                    field_definition_id=fv.field_definition_id,
                    value=fv.value,
                    is_authored=True,
                )
            )
        for mv in meta_values:
            children.append(
                EventMetaValue(
                    event_id=event.id,
                    meta_field_definition_id=mv.meta_field_definition_id,
                    value=mv.value,
                )
            )
        for tag_name in data.tags:
            children.append(EventTag(event_id=event.id, name=tag_name))

    if children:
        session.add_all(children)

    # The history's first row, so "who created this and when" is answered by the
    # same list as every later edit.
    session.add_all(
        [
            create_event_change(
                event_id=event.id,
                user_id=user_id,
                field="created",
                old_value=None,
                new_value=event.name,
            )
            for event in events
        ]
    )
    await _subscribe_authors_and_owners(
        session,
        project_id,
        [(event, data.owner_id) for event, data in zip(events, events_data, strict=True)],
        author_id=user_id,
    )
    await _commit_plan_write(
        session, project_id=project_id, branch_id=branch_id, slug=slug, is_main=is_main
    )
    return events


async def _subscribe_authors_and_owners(
    session: AsyncSession,
    project_id: uuid.UUID,
    items: Sequence[tuple[Event, uuid.UUID | None]],
    *,
    author_id: uuid.UUID | None,
) -> None:
    """Auto-subscribe each event's author and owner under its discussion home id.

    Uses ``main_counterparts`` in one batched lookup so branch copies subscribe
    to their main twin. Runs best-effort in a savepoint so failures never fail
    event creation.
    """
    if not items or (author_id is None and all(owner is None for _event, owner in items)):
        return

    async def subscribe_all() -> None:
        await session.flush()
        twins = await main_counterparts(
            session, project_id=project_id, events=[event for event, _owner in items]
        )
        for event, owner_id in items:
            home_id = twins.get(event.id, event).id
            for user_id, reason in ((author_id, "author"), (owner_id, "owner")):
                await subscription_service.subscribe(
                    session,
                    user_id=user_id,
                    project_id=project_id,
                    entity_type=subscription_service.EVENT,
                    entity_id=home_id,
                    reason=reason,
                )

    await notification_announce.best_effort(session, "subscribe event author", subscribe_all)


async def update_event(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    data: EventUpdate,
    branch_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
) -> Event:
    is_main = branch_id is None
    event = await get_event(session, slug, event_id, branch_id)
    update_data = data.model_dump(exclude_unset=True)

    # Snapshot tracked fields before mutation for change history
    old_values = {f: getattr(event, f) for f in _TRACKED_FIELDS if f in update_data}

    if "metric_breakdown_columns" in update_data:
        # Guard only newly added breakdown columns before mutating so existing
        # events that already store a version column remain editable; the collector
        # skips that column in ``_is_supported_configured_breakdown_column``.
        held_columns = set(event.metric_breakdown_columns or [])
        await _guard_event_breakdown_columns(
            session,
            project_id=event.project_id,
            event_type_id=event.event_type_id,
            columns=[
                column
                for column in update_data["metric_breakdown_columns"] or []
                if column not in held_columns
            ],
        )

    for field in _PLAIN_UPDATE_FIELDS:
        if field in update_data:
            setattr(event, field, update_data[field])
    if "title" in update_data:
        event.title = (update_data["title"] or "").strip()
    if "superseded_by_event_id" in update_data:
        event.superseded_by_event_id = await _resolve_successor(
            session, event, update_data["superseded_by_event_id"]
        )
    if "owner_id" in update_data:
        if update_data["owner_id"] != event.owner_id:
            await require_project_member_owners(
                session, event.project_id, [update_data["owner_id"]]
            )
        event.owner_id = update_data["owner_id"]

    tracked_new = {f: update_data[f] for f in _TRACKED_FIELDS if f in update_data}
    _record_changes(
        session, event=event, old_values=old_values, new_values=tracked_new, user_id=user_id
    )

    # Replace child rows with one DELETE plus batch INSERT per relation.
    if data.tags is not None:
        _record_list_change(
            session,
            event=event,
            field="tags",
            old=[tag.name for tag in event.tags],
            new=list(data.tags),
            user_id=user_id,
        )
        await session.execute(delete(EventTag).where(EventTag.event_id == event.id))
        await session.flush()
        if data.tags:
            session.add_all([EventTag(event_id=event.id, name=name) for name in data.tags])

    if data.field_values is not None:
        field_values = await _validate_field_values(session, event.event_type_id, data.field_values)
        # Preserve ``is_authored`` on unchanged values because the form resends
        # every field; marking unchanged scan-observed values as authored
        # distorts search ranking and branch diffs.
        authored_before = {
            row.field_definition_id: (row.value, row.is_authored)
            for row in (
                await session.execute(
                    select(EventFieldValue).where(EventFieldValue.event_id == event.id)
                )
            ).scalars()
        }
        _record_keyed_changes(
            session,
            event=event,
            prefix="field",
            names=await _definition_names(
                session,
                FieldDefinition,
                set(authored_before) | {fv.field_definition_id for fv in field_values},
            ),
            old={key: value for key, (value, _authored) in authored_before.items()},
            new={fv.field_definition_id: fv.value for fv in field_values},
            user_id=user_id,
        )
        # VariableValue rows are scan-observed contexts keyed by field_definition_id,
        # not by EventFieldValue rows — manual edits must not wipe them.
        await session.execute(delete(EventFieldValue).where(EventFieldValue.event_id == event.id))
        await session.flush()
        if field_values:
            session.add_all(
                [
                    EventFieldValue(
                        event_id=event.id,
                        field_definition_id=field_value.field_definition_id,
                        value=field_value.value,
                        is_authored=_authored_after_edit(
                            authored_before.get(field_value.field_definition_id),
                            field_value.value,
                        ),
                    )
                    for field_value in field_values
                ]
            )

    if data.meta_values is not None:
        meta_values = await _normalize_meta_values(
            session,
            data.meta_values,
            project_id=event.project_id,
            branch_id=event.branch_id,
        )
        meta_before = _meta_by_definition(
            (mv.meta_field_definition_id, mv.value) for mv in event.meta_values
        )
        meta_after = _meta_by_definition(
            (mv.meta_field_definition_id, mv.value) for mv in meta_values
        )
        _record_keyed_changes(
            session,
            event=event,
            prefix="meta",
            names=await _definition_names(
                session,
                MetaFieldDefinition,
                set(meta_before) | set(meta_after),
            ),
            old=meta_before,
            new=meta_after,
            user_id=user_id,
        )
        await session.execute(delete(EventMetaValue).where(EventMetaValue.event_id == event.id))
        await session.flush()
        if meta_values:
            session.add_all(
                [
                    EventMetaValue(
                        event_id=event.id,
                        meta_field_definition_id=meta_value.meta_field_definition_id,
                        value=meta_value.value,
                    )
                    for meta_value in meta_values
                ]
            )

    await _commit_plan_write(
        session,
        project_id=event.project_id,
        branch_id=event.branch_id,
        slug=slug,
        is_main=is_main,
    )
    await session.refresh(event)
    await attach_event_field_variable_values(session, [event])
    await attach_event_field_observations(session, project_id=event.project_id, events=[event])
    await _attach_template_warnings(session, event)
    return event


async def delete_event(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> str:
    """Delete one event and return its name for the audit log.

    ``event_changes.event_id`` cascades on delete, so the audit entry is the
    only remaining trace of the deleted event.
    """
    is_main = branch_id is None
    event = await get_event(session, slug, event_id, branch_id)
    project_id = event.project_id
    resolved_branch_id = event.branch_id
    # Snapshotted for the same reason as the two ids above: the flush below
    # evicts this instance from the identity map and marks it deleted, so it no
    # longer stands for a live row and must not be read afterwards. Not because
    # the read would raise — both session factories are ``expire_on_commit=False``
    # (database.py, tests/conftest.py), so the attribute would in fact still
    # answer; the rule is about not reading a deleted instance.
    event_name = event.name
    # Run before the delete. String and JSON references have no foreign key and
    # would outlive the event. Anomaly rows are deleted here because their
    # foreign key is SET NULL: a NULL ``event_id`` passes every event filter, so
    # the deleted event could alert again.
    await drop_dangling_event_references(session, project_id=project_id, event_ids=[event.id])
    # A branch row's own discussion is shown through its main twin too; hand it
    # over rather than let the cascade take it.
    if not is_main:
        await rescue_branch_event_threads(session, project_id=project_id, event_ids=[event.id])
    await session.delete(event)
    await _commit_plan_write(
        session,
        project_id=project_id,
        branch_id=resolved_branch_id,
        slug=slug,
        is_main=is_main,
    )
    return event_name


async def bulk_delete_events(
    session: AsyncSession,
    slug: str,
    data: EventBulkDelete,
    branch_id: uuid.UUID | None = None,
) -> list[tuple[uuid.UUID, str]]:
    """Delete the listed events and hand back ``(id, name)`` for each.

    The names are what the audit row keeps: once this returns the ids resolve to
    nothing, so an id-only record of a bulk delete names nothing a reader can
    recognise.
    """
    is_main = branch_id is None
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    # Validate all ids belong to this project and branch and collect names for
    # audit. Compare against ``len(data.event_ids)`` so repeated ids raise 404.
    event_ids = list(dict.fromkeys(data.event_ids))
    deleted: list[tuple[uuid.UUID, str]] = []
    for chunk in chunked(event_ids):
        rows = await session.execute(
            select(Event.id, Event.name).where(
                Event.project_id == project_id,
                Event.branch_id == branch_id,
                Event.id.in_(chunk),
            )
        )
        deleted.extend((event_id, name) for event_id, name in rows)
    if len(deleted) != len(data.event_ids):
        raise HTTPException(status_code=404, detail="One or more events were not found")

    # Same cleanup as the single delete, and it matters MORE here: this is a
    # Core DELETE, so no ORM cascade runs at all and everything not covered by a
    # database-level FK survives untouched.
    await drop_dangling_event_references(session, project_id=project_id, event_ids=event_ids)
    if not is_main:
        await rescue_branch_event_threads(session, project_id=project_id, event_ids=event_ids)
    # Child rows go via FK ondelete=CASCADE in the DB.
    for chunk in chunked(event_ids):
        await session.execute(
            delete(Event).where(
                Event.project_id == project_id,
                Event.branch_id == branch_id,
                Event.id.in_(chunk),
            )
        )
    await _commit_plan_write(
        session, project_id=project_id, branch_id=branch_id, slug=slug, is_main=is_main
    )
    return deleted


async def bulk_update_events(
    session: AsyncSession,
    slug: str,
    data: EventBulkUpdate,
    branch_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
) -> None:
    is_main = branch_id is None
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)
    event_ids = set(data.event_ids)
    if "owner_id" in data.model_fields_set:
        await require_project_member_owners(session, project_id, [data.owner_id])

    present = await session.scalar(
        select(func.count(Event.id)).where(
            Event.project_id == project_id,
            Event.branch_id == branch_id,
            Event.id.in_(event_ids),
        )
    )
    if (present or 0) != len(event_ids):
        raise HTTPException(status_code=404, detail="One or more events were not found")

    # Use ``exclude_unset`` (not ``exclude_none``) so explicit nulls clear
    # ``sunset_at`` or ``owner_id`` while omitted fields stay untouched.
    # ``EventBulkUpdate`` rejects nulls on NOT NULL columns.
    update_values = data.model_dump(exclude={"event_ids"}, exclude_unset=True)

    # Record changes for each event
    if update_values:
        events_result = await session.execute(
            select(Event).where(
                Event.project_id == project_id,
                Event.branch_id == branch_id,
                Event.id.in_(event_ids),
            )
        )
        for event in events_result.scalars().all():
            old_values = {f: getattr(event, f) for f in _TRACKED_FIELDS if f in update_values}
            _record_changes(
                session,
                event=event,
                old_values=old_values,
                new_values={f: update_values[f] for f in _TRACKED_FIELDS if f in update_values},
                user_id=user_id,
            )

    await session.execute(
        sql_update(Event)
        .where(
            Event.project_id == project_id,
            Event.branch_id == branch_id,
            Event.id.in_(event_ids),
        )
        .values(**update_values)
    )
    await _commit_plan_write(
        session, project_id=project_id, branch_id=branch_id, slug=slug, is_main=is_main
    )


async def move_event(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    data: EventMove,
    branch_id: uuid.UUID | None = None,
) -> Event:
    event = await get_event(session, slug, event_id, branch_id)

    query = select(Event).where(
        Event.project_id == event.project_id, Event.branch_id == event.branch_id
    )
    if data.visible_event_ids:
        query = query.where(Event.id.in_(data.visible_event_ids))

    result = await session.execute(
        query.order_by(Event.order.asc(), Event.created_at.desc(), Event.id.asc())
    )
    ordered_events = list(result.scalars().all())
    ordered_ids = [item.id for item in ordered_events]
    if event.id not in ordered_ids:
        raise HTTPException(status_code=400, detail="Event is not present in the visible ordering")

    current_index = ordered_ids.index(event.id)
    target_index = current_index - 1 if data.direction == "up" else current_index + 1
    if target_index < 0 or target_index >= len(ordered_events):
        return event

    target = ordered_events[target_index]
    event.order, target.order = target.order, event.order
    await session.commit()
    await session.refresh(event)
    await attach_event_field_variable_values(session, [event])
    await attach_event_field_observations(session, project_id=event.project_id, events=[event])
    return event


async def reorder_events(
    session: AsyncSession,
    slug: str,
    data: EventReorder,
    branch_id: uuid.UUID | None = None,
) -> list[Event]:
    project_id = await resolve_project_id(session, slug)
    branch_id = await resolve_branch_id(session, project_id, branch_id)

    result = await session.execute(
        select(Event).where(
            Event.project_id == project_id,
            Event.branch_id == branch_id,
            Event.id.in_(data.event_ids),
        )
    )
    events = list(result.scalars().all())
    if len(set(data.event_ids)) != len(data.event_ids):
        # The ownership count below compares distinct ids, so a duplicated id would
        # pass it and raise IndexError in the slot loop.
        raise HTTPException(status_code=400, detail="Duplicate event ids in the requested order")
    if len(events) != len(set(data.event_ids)):
        raise HTTPException(status_code=400, detail="Some events do not belong to this project")

    events_by_id = {event.id: event for event in events}
    sorted_orders = sorted(event.order for event in events)
    for new_index, event_id in enumerate(data.event_ids):
        events_by_id[event_id].order = sorted_orders[new_index]

    await session.commit()
    # One round-trip with selectin relations (event_type/field_values/meta_values/tags)
    # instead of N×refresh after commit.
    refreshed = await session.execute(select(Event).where(Event.id.in_(data.event_ids)))
    by_id = {event.id: event for event in refreshed.scalars().all()}
    ordered_events = [by_id[event_id] for event_id in data.event_ids]
    await attach_event_field_variable_values(session, ordered_events)
    return ordered_events


async def bulk_create_events(
    session: AsyncSession,
    slug: str,
    events_data: list[EventCreate],
    branch_id: uuid.UUID | None = None,
    *,
    user_id: uuid.UUID | None = None,
) -> list[Event]:
    if not events_data:
        return []
    events = await _create_many(
        session, slug, events_data, branch_id, user_id=user_id, number_items=True
    )
    # One round-trip with selectin relations instead of N×refresh after commit.
    event_ids = [event.id for event in events]
    refreshed = await session.execute(select(Event).where(Event.id.in_(event_ids)))
    by_id = {event.id: event for event in refreshed.scalars().all()}
    ordered_events = [by_id[event_id] for event_id in event_ids]
    await attach_event_field_variable_values(session, ordered_events)
    return ordered_events


async def get_event_history(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
) -> list[dict[str, object]]:
    # Validate event belongs to this project
    await get_event(session, slug, event_id, branch_id, strict_branch=False)

    result = await session.execute(
        select(EventChange, User.email)
        .outerjoin(User, EventChange.user_id == User.id)
        .where(EventChange.event_id == event_id)
        .order_by(EventChange.created_at.desc())
    )
    rows = result.all()
    history: list[dict[str, object]] = []
    for change, user_email in rows:
        history.append(
            {
                "id": change.id,
                "event_id": change.event_id,
                "user_id": change.user_id,
                "user_email": user_email,
                # Read ``source``, never ``user_id IS NULL``: a manual edit
                # whose author was deleted (``user_id`` SET NULL) is not a scan.
                "author_label": (
                    SCAN_AUTHOR_LABEL if change.source == EVENT_CHANGE_SOURCE_SCAN else None
                ),
                "field": change.field,
                "old_value": change.old_value,
                "new_value": change.new_value,
                "created_at": change.created_at,
            }
        )
    return history


async def _resolve_successor(
    session: AsyncSession,
    event: Event,
    successor_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """Validate ``successor_id`` before storing it on ``event``.

    Rejects self-references (400) and requires the successor to live in the
    same project and branch (404), preventing cross-project name leaks and
    dangling pointers on branch copy or merge.
    """
    if successor_id is None:
        return None
    if successor_id == event.id:
        raise HTTPException(status_code=400, detail="An event cannot replace itself")
    successor = (
        await session.execute(
            select(Event).where(
                Event.id == successor_id,
                Event.project_id == event.project_id,
                Event.branch_id == event.branch_id,
            )
        )
    ).scalar_one_or_none()
    if successor is None:
        raise HTTPException(status_code=404, detail="Successor event not found")
    return successor.id
