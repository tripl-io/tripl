"""Document building helpers for the search index.

Converts every project entity kind in ``SearchEntityType``
(``schemas/search.py``) into ``BuiltDocument`` instances ready to be stored as
``SearchDocument`` rows, with one ``_<kind>_document`` builder per kind.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_tag import EventTag
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.fact_table import FactTable
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.services.projects.project_links import legacy_project_path
from tripl.services.search.search_doc_documents import build_doc_documents
from tripl.services.search.search_document_base import (
    BuiltDocument,
    _clean,
    _join,
    _spaced_identifiers,
)


def _is_sensitive(sensitivity: str | None) -> bool:
    return (sensitivity or "none") != "none"


#: Generation stamp for documents produced by these builders.
#: Bump whenever a change alters indexed document text or adds/removes
#: searchable entity kinds. Do not bump for text-preserving refactors.
#: The staleness sweep uses this to find working branches not yet rebuilt
#: (``content_hash`` only detects diffs once a rebuild runs).
DOCUMENT_BUILDER_VERSION = 4


# Callers reindex inside their own transaction, sharing the ORM identity map
# where ``selectinload`` will not overwrite already-loaded collections. Pass
# ``populate_existing=True`` on the four collection-loading queries
# (``EventType``, ``Event``, ``VariableValue``, ``EventTypeRelation``) so
# bulk-replaced children are seen, but NOT on ``Variable`` (refreshing it
# expires caller-loaded ``value_contexts`` and triggers async lazy-load errors).
async def build_documents(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    slug: str,
) -> list[BuiltDocument]:
    event_types = list(
        await session.scalars(
            select(EventType)
            .where(EventType.project_id == project_id, EventType.branch_id == branch_id)
            .options(selectinload(EventType.field_definitions))
            .execution_options(populate_existing=True)
        )
    )
    event_types_by_id = {event_type.id: event_type for event_type in event_types}

    meta_fields = list(
        await session.scalars(
            select(MetaFieldDefinition).where(
                MetaFieldDefinition.project_id == project_id,
                MetaFieldDefinition.branch_id == branch_id,
            )
        )
    )

    events = list(
        await session.scalars(
            select(Event)
            .where(Event.project_id == project_id, Event.branch_id == branch_id)
            .options(
                selectinload(Event.event_type),
                selectinload(Event.field_values).selectinload(EventFieldValue.field_definition),
                selectinload(Event.meta_values).selectinload(EventMetaValue.meta_field_definition),
                selectinload(Event.tags),
            )
            .execution_options(populate_existing=True)
        )
    )

    variables = list(
        await session.scalars(
            select(Variable).where(
                Variable.project_id == project_id,
                Variable.branch_id == branch_id,
            )
        )
    )
    # Sorted deterministically: the demo embedding fixture keys documents by
    # sha256(embed_text), so text joined from these rows must not depend on
    # dialect-specific row order (SQLite fixture generation vs Postgres
    # runtime) — the query itself has no ORDER BY.
    variable_values = sorted(
        await session.scalars(
            select(VariableValue)
            .where(
                VariableValue.project_id == project_id,
                VariableValue.branch_id == branch_id,
            )
            .options(
                selectinload(VariableValue.variable),
                selectinload(VariableValue.event),
                selectinload(VariableValue.field_definition),
            )
            .execution_options(populate_existing=True)
        ),
        key=_variable_value_sort_key,
    )
    contexts_by_event_field: dict[tuple[uuid.UUID, uuid.UUID], list[VariableValue]] = {}
    contexts_by_variable: dict[uuid.UUID, list[VariableValue]] = {}
    for context in variable_values:
        contexts_by_event_field.setdefault(
            (context.event_id, context.field_definition_id),
            [],
        ).append(context)
        contexts_by_variable.setdefault(context.variable_id, []).append(context)
    relations = list(
        await session.scalars(
            select(EventTypeRelation)
            .where(
                EventTypeRelation.project_id == project_id,
                EventTypeRelation.branch_id == branch_id,
            )
            .options(
                selectinload(EventTypeRelation.source_event_type),
                selectinload(EventTypeRelation.target_event_type),
                selectinload(EventTypeRelation.source_field),
                selectinload(EventTypeRelation.target_field),
            )
            .execution_options(populate_existing=True)
        )
    )

    # Metrics, fact tables, scans and alert rules are GLOBAL, project-scoped
    # entities (not plan-branched), so they are queried by project_id only; the
    # same documents are duplicated into each branch's index — consistent with
    # the per-branch index design. Ordered by name for
    # deterministic output.
    metrics = list(
        await session.scalars(
            select(MetricDefinition)
            .where(MetricDefinition.project_id == project_id)
            .order_by(MetricDefinition.name)
        )
    )
    fact_tables = list(
        await session.scalars(
            select(FactTable).where(FactTable.project_id == project_id).order_by(FactTable.name)
        )
    )
    scan_configs = list(
        await session.scalars(
            select(ScanConfig).where(ScanConfig.project_id == project_id).order_by(ScanConfig.name)
        )
    )
    # An AlertRule has no project_id of its own — it reaches its project through
    # its destination, so this joins rather than filtering directly.
    alert_rules = list(
        await session.scalars(
            select(AlertRule)
            .join(AlertDestination, AlertDestination.id == AlertRule.destination_id)
            .where(AlertDestination.project_id == project_id)
            .order_by(AlertRule.name)
        )
    )

    documents: list[BuiltDocument] = []
    for event_type in event_types:
        documents.append(_event_type_document(event_type, slug))
        for field in sorted(event_type.field_definitions, key=lambda item: item.order):
            documents.append(_field_document(field, event_type, slug))

    for meta_field in meta_fields:
        documents.append(_meta_field_document(meta_field, slug))

    for event in events:
        event_type = event_types_by_id.get(event.event_type_id, event.event_type)
        documents.append(_event_document(event, event_type, slug, contexts_by_event_field))
        for tag in event.tags:
            documents.append(_tag_document(tag, event, event_type, slug))

    for variable in variables:
        documents.append(
            _variable_document(variable, slug, contexts_by_variable.get(variable.id, []))
        )

    for relation in relations:
        documents.append(_relation_document(relation, slug))

    for metric in metrics:
        documents.append(_metric_document(metric, slug))

    for fact_table in fact_tables:
        documents.append(_fact_table_document(fact_table, slug))

    scan_config_names = {config.id: config.name for config in scan_configs}
    for scan_config in scan_configs:
        documents.append(_scan_config_document(scan_config, slug))

    for alert_rule in alert_rules:
        documents.append(_alert_rule_document(alert_rule, slug, scan_config_names))

    # Docs catalog notes are project- and org-scoped, not plan-branched.
    documents.extend(await build_doc_documents(session, project_id, slug))

    return documents


def _event_type_document(event_type: EventType, slug: str) -> BuiltDocument:
    fields = sorted(event_type.field_definitions, key=lambda field: field.order)
    field_text = _join(
        [
            _join(
                [
                    field.name,
                    field.display_name,
                    field.field_type,
                    field.description,
                    " ".join(field.enum_options or []),
                ]
            )
            for field in fields
        ]
    )
    return BuiltDocument(
        entity_type="event_type",
        entity_id=event_type.id,
        parent_event_id=None,
        title=event_type.display_name,
        subtitle=event_type.name,
        description=_clean(event_type.description),
        body=_join([event_type.description, field_text]),
        keywords=_join(
            [
                event_type.name,
                event_type.display_name,
                _spaced_identifiers([event_type.name]),
            ]
        ),
        route_path=legacy_project_path(slug, f"/events/{event_type.name}"),
    )


def _field_document(field: FieldDefinition, event_type: EventType, slug: str) -> BuiltDocument:
    return BuiltDocument(
        entity_type="field",
        entity_id=field.id,
        parent_event_id=None,
        title=field.display_name or field.name,
        subtitle=f"{event_type.display_name} field",
        description=_clean(field.description),
        body=_join(
            [
                field.name,
                field.description,
                field.field_type,
                "required" if field.is_required else "",
                " ".join(field.enum_options or []),
            ]
        ),
        keywords=_join(
            [
                field.name,
                field.display_name,
                event_type.name,
                event_type.display_name,
                _spaced_identifiers([field.name, event_type.name]),
            ]
        ),
        route_path=legacy_project_path(slug, "/event-types"),
    )


def _meta_field_document(meta_field: MetaFieldDefinition, slug: str) -> BuiltDocument:
    return BuiltDocument(
        entity_type="meta_field",
        entity_id=meta_field.id,
        parent_event_id=None,
        title=meta_field.display_name or meta_field.name,
        subtitle="Meta field",
        body=_join(
            [
                meta_field.name,
                meta_field.field_type,
                "required" if meta_field.is_required else "",
                " ".join(meta_field.enum_options or []),
                meta_field.default_value if not _is_sensitive(meta_field.sensitivity) else "",
            ]
        ),
        keywords=_join(
            [
                meta_field.name,
                meta_field.display_name,
                _spaced_identifiers([meta_field.name]),
            ]
        ),
        route_path=legacy_project_path(slug, "/meta-fields"),
    )


def _variable_value_sort_key(context: VariableValue) -> tuple[str, str, str, str, str]:
    return (
        _clean(context.variable.name),
        _clean(context.event.name),
        _clean(context.field_definition.name),
        _clean(context.source_column),
        _clean(context.value_kind),
    )


def _event_document(
    event: Event,
    event_type: EventType | None,
    slug: str,
    contexts_by_event_field: Mapping[tuple[uuid.UUID, uuid.UUID], list[VariableValue]],
) -> BuiltDocument:
    """Build the search document for one event.

    ``keywords`` holds identity text, ``is_authored`` values and value-free bindings:
    the 3.5 and 3.25 tiers of ``search_query.BOOST_LADDER_EXPRESSION`` rely on it.
    ``body`` holds all non-sensitive values. A scan merge that changes a value clears
    ``is_authored``, so the value leaves ``keywords`` on the next reindex.
    """
    field_names: list[str] = []
    safe_values: list[str] = []
    authored_values: list[str] = []
    variable_context_text: list[str] = []
    variable_context_keywords: list[str] = []
    # field_values / meta_values / tags are selectin relationships with no
    # order_by; iterate them sorted so the embed text (and therefore the demo
    # fixture's sha256 key) is identical across dialects.
    for field_value in sorted(
        event.field_values,
        key=lambda item: (item.field_definition.order, item.field_definition.name),
    ):
        field = field_value.field_definition
        field_names.extend([field.name, field.display_name, field.description])
        if not _is_sensitive(field.sensitivity):
            safe_values.append(field_value.value)
            # Nested inside the sensitivity guard on purpose: it is the outer
            # precondition for ANY value of this field reaching the index, and a
            # sibling `if field_value.is_authored` at loop level would leak a
            # hand-typed secret into keywords and into `embed_text_for`.
            if field_value.is_authored:
                authored_values.append(field_value.value)
            contexts = contexts_by_event_field.get((event.id, field_value.field_definition_id), [])
            variable_context_text.append(
                _variable_context_text(contexts, include_event_names=False)
            )
            variable_context_keywords.append(
                _variable_context_text(
                    contexts,
                    include_event_names=False,
                    include_values=False,
                )
            )

    meta_names: list[str] = []
    safe_meta_values: list[str] = []
    # Names once per FIELD, values once per row. A multi-valued field
    # has several rows, and extending the names inside the loop
    # would repeat "jira" once per key and weight the field by how many tickets
    # happen to be attached to the event.
    seen_meta_fields: set[uuid.UUID] = set()
    for meta_value in sorted(event.meta_values, key=lambda item: item.meta_field_definition.name):
        meta_field = meta_value.meta_field_definition
        if meta_field.id not in seen_meta_fields:
            seen_meta_fields.add(meta_field.id)
            meta_names.extend([meta_field.name, meta_field.display_name])
        if not _is_sensitive(meta_field.sensitivity):
            safe_meta_values.append(meta_value.value)

    tag_names = sorted(tag.name for tag in event.tags)
    event_type_names = []
    if event_type is not None:
        event_type_names = [event_type.name, event_type.display_name, event_type.description]

    return BuiltDocument(
        entity_type="event",
        entity_id=event.id,
        parent_event_id=event.id,
        title=event.name,
        subtitle=event_type.display_name if event_type is not None else "",
        description=_clean(event.description),
        body=_join(
            [
                event.title,
                event.description,
                " ".join(event_type_names),
                " ".join(field_names),
                " ".join(safe_values),
                " ".join(variable_context_text),
                " ".join(meta_names),
                " ".join(safe_meta_values),
                " ".join(tag_names),
            ]
        ),
        # Identity, authored values, and value-free bindings only. Keep
        # observed values (``safe_values``, full ``variable_context_text``) in
        # ``body`` so the 3.5 and 3.25 tiers never fire on harvested values.
        keywords=_join(
            [
                event.name,
                event.title,
                event.source_name,
                " ".join(event_type_names),
                " ".join(tag_names),
                # Guard against NULL in legacy rows so a single bad row cannot
                # break the whole branch reindex with a TypeError.
                " ".join(event.metric_breakdown_columns or []),
                " ".join(authored_values),
                " ".join(variable_context_keywords),
                _spaced_identifiers([event.name, event.source_name]),
            ]
        ),
        route_path=legacy_project_path(slug, f"/monitoring/event/{event.id}"),
        archived=(event.status == "archived"),
    )


def _tag_document(
    tag: EventTag,
    event: Event,
    event_type: EventType | None,
    slug: str,
) -> BuiltDocument:
    return BuiltDocument(
        entity_type="tag",
        entity_id=tag.id,
        parent_event_id=event.id,
        title=f"#{tag.name}",
        subtitle=event.name,
        description=_clean(event.description),
        body=_join(
            [
                tag.name,
                event.name,
                event.description,
                event_type.display_name if event_type is not None else "",
            ]
        ),
        # Deliberately NOT run through ``_spaced_identifiers``: a
        # tag document's keywords are exactly the tag name, which is what the
        # 4.0 "keywords ARE the query" tier compares for equality. Appending an
        # alias here would delete that tier for every tag.
        keywords=tag.name,
        route_path=legacy_project_path(slug, f"/monitoring/event/{event.id}"),
        archived=(event.status == "archived"),
    )


def _variable_document(
    variable: Variable,
    slug: str,
    contexts: list[VariableValue],
) -> BuiltDocument:
    """Build the search document for one variable.

    Observed values stay in ``body`` so concrete values remain searchable, while
    ``keywords`` holds only the variable's identity and value-free bindings
    (matching ``_event_document`` for the 3.5 and 3.25 ranking tiers).
    """
    context_text = _variable_context_text(contexts, include_event_names=True)
    context_keywords = _variable_context_text(
        contexts,
        include_event_names=True,
        include_values=False,
    )
    return BuiltDocument(
        entity_type="variable",
        entity_id=variable.id,
        parent_event_id=None,
        title=f"${{{variable.name}}}",
        subtitle=variable.variable_type,
        description=_clean(variable.description),
        body=_join([variable.name, variable.source_name, variable.description, context_text]),
        keywords=_join(
            [
                variable.name,
                variable.source_name,
                context_keywords,
                _spaced_identifiers([variable.name, variable.source_name]),
            ]
        ),
        route_path=legacy_project_path(slug, "/variables"),
    )


def _variable_context_text(
    contexts: list[VariableValue],
    *,
    include_event_names: bool,
    include_values: bool = True,
) -> str:
    """Flatten a variable's bindings and column-sampled values into indexable text.

    With ``include_values=False`` (used for event and variable ``keywords``),
    column-sampled values are omitted so they stay in ``body`` only. Sensitive
    fields never contribute values under either setting.
    """
    parts: list[str] = []
    for context in contexts:
        field = context.field_definition
        include_field_values = include_values and not _is_sensitive(field.sensitivity)
        safe_values = " ".join(context.values or []) if include_field_values else ""
        parts.append(
            _join(
                [
                    context.variable.name,
                    context.variable.source_name,
                    context.source_column,
                    context.value_kind,
                    str(context.observed_count),
                    context.event.name if include_event_names else "",
                    field.name,
                    field.display_name,
                    safe_values,
                ]
            )
        )
    return _join(parts)


def _relation_document(relation: EventTypeRelation, slug: str) -> BuiltDocument:
    source_type = relation.source_event_type
    target_type = relation.target_event_type
    source_field = relation.source_field
    target_field = relation.target_field
    return BuiltDocument(
        entity_type="relation",
        entity_id=relation.id,
        parent_event_id=None,
        title=f"{source_type.display_name} -> {target_type.display_name}",
        subtitle=relation.relation_type,
        description=_clean(relation.description),
        body=_join(
            [
                relation.description,
                source_type.name,
                source_type.display_name,
                target_type.name,
                target_type.display_name,
                source_field.name,
                source_field.display_name,
                target_field.name,
                target_field.display_name,
            ]
        ),
        keywords=_join(
            [
                relation.relation_type,
                source_field.name,
                target_field.name,
                _spaced_identifiers([source_field.name, target_field.name]),
            ]
        ),
        route_path=legacy_project_path(slug, "/relations"),
    )


def _scan_config_document(scan_config: ScanConfig, slug: str) -> BuiltDocument:
    """A scan configuration, findable by name and by the columns it is wired to.

    Route is the scan's own page rather than the list, so a hit lands where the
    configuration can be read (App.tsx registers /p/:slug/scans/:scanId).
    """
    return BuiltDocument(
        entity_type="scan_config",
        entity_id=scan_config.id,
        parent_event_id=None,
        title=scan_config.name,
        subtitle=_clean(scan_config.interval),
        description="",
        body=_join(
            [
                scan_config.event_type_column,
                scan_config.event_name_format,
                scan_config.time_column,
                # The warehouse SQL, so "which scan reads table X" is answerable.
                scan_config.base_query,
                scan_config.platform_column,
                scan_config.app_version_column,
            ]
        ),
        keywords=_join([scan_config.name, _spaced_identifiers([scan_config.name])]),
        route_path=legacy_project_path(slug, f"/scans/{scan_config.id}"),
        archived=False,
    )


def _alert_rule_document(
    alert_rule: AlertRule,
    slug: str,
    scan_config_names: dict[uuid.UUID, str],
) -> BuiltDocument:
    """Build the search document for an alert rule.

    Indexes the name and message templates, omitting ``include_*`` booleans that
    would match every rule equally. Disabled rules remain indexed with
    ``archived=False`` so default search still finds them.
    """
    return BuiltDocument(
        entity_type="alert_rule",
        entity_id=alert_rule.id,
        parent_event_id=None,
        title=alert_rule.name,
        subtitle=_clean(
            scan_config_names.get(alert_rule.scan_config_id, "")
            if alert_rule.scan_config_id is not None
            else ""
        ),
        description="",
        body=_join([alert_rule.message_template, alert_rule.items_template]),
        keywords=_join([alert_rule.name, _spaced_identifiers([alert_rule.name])]),
        route_path=legacy_project_path(slug, "/alerting"),
        archived=False,
    )


def _metric_document(metric: MetricDefinition, slug: str) -> BuiltDocument:
    return BuiltDocument(
        entity_type="metric",
        entity_id=metric.id,
        parent_event_id=None,
        title=metric.display_name,
        subtitle=metric.name,
        description=_clean(metric.description),
        body=_join(
            [
                metric.description,
                metric.kind,
                metric.aggregation,
                metric.composition,
                metric.unit,
                " ".join(metric.breakdown_columns or []),
                metric.app_version_column,
                metric.platform_column,
            ]
        ),
        keywords=_join(
            [
                metric.name,
                metric.display_name,
                metric.unit,
                metric.kind,
                _spaced_identifiers([metric.name]),
            ]
        ),
        route_path=legacy_project_path(slug, f"/monitoring/metric/{metric.id}"),
        archived=(metric.status == "archived"),
    )


def _fact_table_document(fact_table: FactTable, slug: str) -> BuiltDocument:
    column_names = [
        column["name"]
        for column in (fact_table.columns or [])
        if isinstance(column, dict) and "name" in column
    ]
    filter_names = [
        row_filter["name"]
        for row_filter in (fact_table.row_filters or [])
        if isinstance(row_filter, dict) and "name" in row_filter
    ]
    return BuiltDocument(
        entity_type="fact_table",
        entity_id=fact_table.id,
        parent_event_id=None,
        title=fact_table.display_name,
        subtitle=fact_table.name,
        description=_clean(fact_table.description),
        body=_join(
            [
                fact_table.description,
                fact_table.timestamp_column,
                " ".join(column_names),
                " ".join(fact_table.identifier_columns or []),
                " ".join(filter_names),
            ]
        ),
        keywords=_join(
            [
                fact_table.name,
                fact_table.display_name,
                " ".join(column_names),
                _spaced_identifiers([fact_table.name, *column_names]),
            ]
        ),
        route_path=legacy_project_path(slug, f"/metrics/fact-tables/{fact_table.id}/edit"),
    )
