"""Search service: public API and index write path.

Stable import surface for callers and owner of the write path: incremental
branch reindexing (:func:`_reindex_branch_documents`), builder-version stamps,
demo-fixture embeddings, and ``text_vector`` updates.

``search_documents`` builds the documents this module stores. ``search_query`` is
the read side: querying, ranking, and result shaping.
"""

from __future__ import annotations

import dataclasses
import logging
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence

import regex
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core import safe_regex
from tripl.core.id_chunks import chunked
from tripl.core.name_template import NAME_FORMAT_PATTERN, apply_name_format, format_keys
from tripl.jobs.catalog import EMBED_SEARCH_DOCUMENTS, REINDEX_SEARCH_BRANCH
from tripl.jobs.queue import enqueue_in_tx, enqueue_now
from tripl.models.event import Event
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.search_document import SearchDocument
from tripl.models.user import User
from tripl.schemas.search import (
    SearchEntityType,
    SearchResponse,
    SearchResult,
    SearchVariant,
    SearchVariantGroup,
)
from tripl.services.demo.search_embeddings import (
    apply_demo_embedding_fixture,
    load_demo_embedding_fixture,
)
from tripl.services.docs import docs_access
from tripl.services.plan.plan_branch_lookup import resolve_branch_id
from tripl.services.projects.project_links import project_org_slugs, qualify_project_path
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.services.search.embedding_service import embedding_provenance, sanitize_embedding
from tripl.services.search.search_document_base import BuiltDocument
from tripl.services.search.search_documents import DOCUMENT_BUILDER_VERSION
from tripl.services.search.search_documents import (
    build_documents as _build_documents,
)
from tripl.services.search.search_query import (
    _is_postgres,
    _safe_limit,
    fallback_score,
    merge_results,
)
from tripl.services.search.search_query import (
    enrich_event_hits as _enrich_event_hits,
)
from tripl.services.search.search_query import (
    finalize_results as _finalize_results,
)
from tripl.services.search.search_query import (
    postgres_search as _postgres_search,
)
from tripl.services.search.search_query import (
    sanitize_query as _sanitize_query,
)
from tripl.services.search.search_query import (
    sqlite_search as _sqlite_search,
)
from tripl.services.search.search_query import (
    token_boundary_regex as _token_boundary_regex,
)
from tripl.services.settings import app_settings_service
from tripl.services.settings.app_settings_ai import AiConfig

logger = logging.getLogger(__name__)

# Re-export types / helpers that tests and callers may reference directly.
__all__ = [
    "CANDIDATE_WINDOW",
    "AiConfig",
    "BuiltDocument",
    "ReindexOutcome",
    "SearchEntityType",
    "SearchResponse",
    "SearchResult",
    "_finalize_results",
    "_sanitize_query",
    "_token_boundary_regex",
    "fallback_score",
    "group_event_variants",
    "merge_results",
    "refresh_committed_branch",
    "reindex_branch",
    "reindex_project_branch",
    "sanitize_embedding",
    "search_project",
]


def _doc_to_model(
    doc: BuiltDocument,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    ai_config: AiConfig,
) -> SearchDocument:
    return SearchDocument(
        project_id=project_id,
        branch_id=branch_id,
        entity_type=doc.entity_type,
        entity_id=doc.entity_id,
        parent_event_id=doc.parent_event_id,
        title=doc.title,
        subtitle=doc.subtitle,
        description=doc.description,
        body=doc.body,
        keywords=doc.keywords,
        route_path=doc.route_path,
        archived=doc.archived,
        content_hash=doc.content_hash,
        builder_version=DOCUMENT_BUILDER_VERSION,
        embedding_status="pending" if ai_config.search_embeddings_enabled else "disabled",
        embedding_model=embedding_provenance(ai_config)
        if ai_config.search_embeddings_enabled
        else None,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class ReindexOutcome:
    """What a reindex DID, which is not the same as what it was configured to do.

    The operator reading ``embeddings_scheduled`` is deciding whether to go and
    look at the queue, so it means "a task was queued for the worker".
    """

    documents_indexed: int
    embeddings_scheduled: bool


async def reindex_branch(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID | None = None,
    *,
    schedule_embeddings: bool = True,
) -> ReindexOutcome:
    project_id = await resolve_project_id(session, slug)
    resolved_branch_id = await resolve_branch_id(session, project_id, branch_id)
    return await reindex_project_branch(
        session,
        project_id=project_id,
        branch_id=resolved_branch_id,
        slug=slug,
        schedule_embeddings=schedule_embeddings,
    )


# Stale rows are deleted by primary key in bounded chunks so the ``IN ()``
# list stays a sane size for the driver/planner on large branches.
_REINDEX_DELETE_CHUNK = 500


def _embedding_state_reusable(
    *,
    status: str,
    model: str | None,
    enabled: bool,
    current_model: str,
    demo_fixture_model: str | None = None,
) -> bool:
    """Return whether a content-unchanged row's embedding state can be kept.

    Never reuses ``failed`` rows, so a reindex retries them. When enabled, keeps
    every ``pending`` row, but ``ready`` rows only under ``current_model``: the
    index must not mix vector spaces. When disabled, keeps ``disabled`` rows, plus
    ``ready`` rows stamped with ``demo_fixture_model``.
    """
    if not enabled:
        if status == "ready" and demo_fixture_model is not None:
            return model == demo_fixture_model
        return status == "disabled"
    return status == "pending" or (status == "ready" and model == current_model)


async def _reindex_branch_documents(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    slug: str | None = None,
) -> tuple[int, AiConfig]:
    """Incrementally rebuild a branch's search index without committing.

    A row is kept only if its ``content_hash`` is unchanged and its embedding state
    is reusable; every other row is deleted and re-inserted. Returns the document
    count and the ``AiConfig``. The caller queues embeddings with it, then commits.
    """
    # A transaction lock serializes reindexes of the same branch across API
    # and worker processes. Commit or rollback releases it automatically.
    if _is_postgres(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": int.from_bytes(branch_id.bytes[:8], signed=True)},
        )

    project_slug = slug or await _project_slug(session, project_id)
    documents = await _build_documents(session, project_id, branch_id, project_slug)
    # Resolve the owning organization's embedding config.
    ai_config = await app_settings_service.get_embedding_config_for_project(session, project_id)
    demo_fixture_model = await _demo_fixture_model(session, project_id, ai_config)

    existing_rows = (
        await session.execute(
            select(
                SearchDocument.id,
                SearchDocument.entity_type,
                SearchDocument.entity_id,
                SearchDocument.content_hash,
                SearchDocument.builder_version,
                SearchDocument.embedding_status,
                SearchDocument.embedding_model,
            ).where(
                SearchDocument.project_id == project_id,
                SearchDocument.branch_id == branch_id,
            )
        )
    ).all()
    existing = {(row.entity_type, row.entity_id): row for row in existing_rows}

    keep_ids: set[uuid.UUID] = set()
    to_insert: list[BuiltDocument] = []
    for doc in documents:
        row = existing.get((doc.entity_type, doc.entity_id))
        if (
            row is not None
            and row.content_hash == doc.content_hash
            and _embedding_state_reusable(
                status=row.embedding_status,
                model=row.embedding_model,
                enabled=ai_config.search_embeddings_enabled,
                current_model=embedding_provenance(ai_config),
                demo_fixture_model=demo_fixture_model,
            )
        ):
            keep_ids.add(row.id)
        else:
            to_insert.append(doc)

    delete_ids = [row.id for row in existing.values() if row.id not in keep_ids]
    for chunk in chunked(delete_ids, _REINDEX_DELETE_CHUNK):
        await session.execute(delete(SearchDocument).where(SearchDocument.id.in_(chunk)))

    # A KEPT row was written by an older builder generation but its stored text
    # is byte-identical to what the current builders just produced — that is what
    # the content_hash comparison above proved. So it is current in substance and
    # only its stamp is behind; stamping it here is what lets the staleness sweep
    # converge. Without this a branch whose documents all survive the diff would
    # come back due on every pass, forever.
    restamp_ids = [
        row.id
        for row in existing.values()
        if row.id in keep_ids and row.builder_version != DOCUMENT_BUILDER_VERSION
    ]
    for chunk in chunked(restamp_ids, _REINDEX_DELETE_CHUNK):
        await session.execute(
            update(SearchDocument)
            .where(SearchDocument.id.in_(chunk))
            .values(builder_version=DOCUMENT_BUILDER_VERSION)
        )
    if to_insert:
        session.add_all(
            [
                _doc_to_model(
                    doc,
                    project_id=project_id,
                    branch_id=branch_id,
                    ai_config=ai_config,
                )
                for doc in to_insert
            ]
        )
    await session.flush()
    if _is_postgres(session):
        await _refresh_text_vectors(session, project_id, branch_id)
    return len(documents), ai_config


async def reindex_project_branch(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    slug: str | None = None,
    schedule_embeddings: bool = True,
    commit: bool = True,
) -> ReindexOutcome:
    """Rebuild a branch's search index and optionally queue embeddings.

    With ``commit=False``, document writes and the queued embedding job stay
    uncommitted in the caller's transaction so both commit or roll back together.
    """
    count, ai_config = await _reindex_branch_documents(
        session,
        project_id=project_id,
        branch_id=branch_id,
        slug=slug,
    )
    await _apply_demo_search_embeddings(
        session,
        project_id=project_id,
        branch_id=branch_id,
        ai_config=ai_config,
    )
    scheduled = False
    if schedule_embeddings:
        scheduled = await _queue_embedding_refresh(
            session, project_id, branch_id, ai_config=ai_config
        )
    if commit:
        await session.commit()
    return ReindexOutcome(documents_indexed=count, embeddings_scheduled=scheduled)


async def reindex_main_branch(
    session: AsyncSession, project_id: uuid.UUID, *, slug: str | None = None
) -> ReindexOutcome:
    """Rebuild the main branch index after mutating a project-global entity.

    Non-branched entities (metrics, fact tables, scan configs, alert rules, docs)
    refresh only main eagerly. Working branches pick them up on next rebuild.
    """
    main_branch_id = await resolve_branch_id(session, project_id, None)
    return await reindex_project_branch(
        session, project_id=project_id, branch_id=main_branch_id, slug=slug
    )


async def refresh_committed_branch(
    session: AsyncSession, *, project_id: uuid.UUID, branch_id: uuid.UUID, slug: str
) -> None:
    """Refresh a branch's index after its plan write is committed; never raises.

    The worker rebuilds it, so the caller does not wait. It is rebuilt here, in a
    session of its own, only where no worker runs (not PostgreSQL) or the enqueue
    failed, so the branch never stays stale.
    """
    try:
        if _is_postgres(session) and await _queue_branch_reindex(project_id, branch_id):
            return
        async with AsyncSession(session.bind, expire_on_commit=False) as reindex_session:
            await reindex_project_branch(
                reindex_session, project_id=project_id, branch_id=branch_id, slug=slug
            )
    except Exception:
        logger.exception("Failed to refresh the search index of branch %s", branch_id)


async def _demo_fixture_model(
    session: AsyncSession,
    project_id: uuid.UUID,
    ai_config: AiConfig,
) -> str | None:
    """Fixture model whose stamped rows the incremental reindex may reuse.

    Non-``None`` only for the keyless demo case (embeddings disabled, Postgres,
    demo project, fixture present) — everywhere else the plain
    :func:`_embedding_state_reusable` rules apply unchanged.
    """
    if ai_config.search_embeddings_enabled or not _is_postgres(session):
        return None
    is_demo = await session.scalar(select(Project.is_demo).where(Project.id == project_id))
    if not is_demo:
        return None
    fixture = load_demo_embedding_fixture()
    return fixture.model if fixture is not None else None


async def _apply_demo_search_embeddings(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    ai_config: AiConfig,
) -> int:
    """Stamp precomputed fixture vectors on PostgreSQL demo projects.

    Skipped whenever live embeddings are enabled: live queries match on
    ``embedding_provenance`` while the fixture stores only a model name, so
    stamped rows would never match live vectors and would fail staleness checks.
    """
    if not _is_postgres(session):
        return 0
    is_demo = await session.scalar(select(Project.is_demo).where(Project.id == project_id))
    if not is_demo:
        return 0
    fixture = load_demo_embedding_fixture()
    if fixture is None:
        return 0
    if ai_config.search_embeddings_enabled:
        return 0
    return await apply_demo_embedding_fixture(
        session,
        project_id=project_id,
        branch_id=branch_id,
    )


#: Minimum candidate window fetched per retrieval leg before fusion (matches
#: ``GET /search``'s 100-row cap). Keeping a fixed floor prevents smaller page
#: limits from dropping dual-leg overlap and reordering top hits.
#: :func:`search_project` fetches ``max(limit, CANDIDATE_WINDOW) + 1`` so the
#: probe row detects truncation without ever entering the returned page.
CANDIDATE_WINDOW = 100


async def search_project(
    session: AsyncSession,
    slug: str,
    query: str,
    *,
    branch_id: uuid.UUID | None = None,
    entity_types: list[SearchEntityType] | None = None,
    include_archived: bool = False,
    limit: int = 20,
    semantic: bool = True,
    group_variants: bool = False,
    project_id: uuid.UUID | None = None,
    viewer: User | None = None,
    also_exclude_doc_ids: Sequence[uuid.UUID] = (),
) -> SearchResponse:
    # ``viewer`` filters hidden docs inside each query before ``LIMIT``
    # (``None`` sees only universally visible notes). Supplying ``project_id``
    # skips slug resolution and ignores ``slug``. Sanitize here, the single
    # funnel for HTTP and ``ai_service.ask_plan``, before the dialect split.
    normalized_query = _sanitize_query(query)
    if not normalized_query:
        return SearchResponse(items=[], total=0, truncated=False, semantic_used=False)

    if project_id is None:
        project_id = await resolve_project_id(session, slug)
    resolved_branch_id = await resolve_branch_id(session, project_id, branch_id)
    await _ensure_index_exists(session, project_id, resolved_branch_id)

    exclude_doc_ids = list(also_exclude_doc_ids)
    if not entity_types or "doc" in entity_types:
        exclude_doc_ids += await docs_access.hidden_doc_ids(
            session, viewer.id if viewer is not None else None, project_id
        )

    capped_limit = _safe_limit(limit)
    candidate_limit = max(capped_limit, CANDIDATE_WINDOW)
    # One row past the window, so a full window can be told apart from "that was
    # everything". See CANDIDATE_WINDOW for why the probe cannot
    # reach an answer.
    retrieval_limit = candidate_limit + 1

    if _is_postgres(session):
        project_is_demo = bool(
            await session.scalar(select(Project.is_demo).where(Project.id == project_id))
        )
        items, semantic_used = await _postgres_search(
            session,
            project_id=project_id,
            branch_id=resolved_branch_id,
            query=normalized_query,
            entity_types=entity_types,
            include_archived=include_archived,
            limit=retrieval_limit,
            project_is_demo=project_is_demo,
            semantic=semantic,
            exclude_doc_ids=exclude_doc_ids,
        )
    else:
        items = await _sqlite_search(
            session,
            project_id=project_id,
            branch_id=resolved_branch_id,
            query=normalized_query,
            entity_types=entity_types,
            include_archived=include_archived,
            limit=retrieval_limit,
            exclude_doc_ids=exclude_doc_ids,
        )
        semantic_used = False

    # Whether hits exist past the window, observed on the raw retrieval: after
    # folding, a full window can shrink to fewer rows than the page holds, and
    # the row count alone would then claim the answer is complete.
    window_overflowed = False
    if group_variants:
        window_overflowed = len(items) > candidate_limit
        # Finalize at ``candidate_limit`` first (dropping the probe row so it is
        # never folded), fold variants across the full window, then trim to
        # ``capped_limit`` so collapsed groups do not shrink the page or miss
        # members past the page boundary.
        items = await _group_event_variants(
            session,
            _finalize_results(items, candidate_limit),
            project_id=project_id,
            branch_id=resolved_branch_id,
        )
    # The retrieved set, measured BEFORE the trim: `total` is `len(items)` by
    # construction and therefore equals `limit` on any full page, so it can never
    # say whether hits were dropped. This count is free — the rows
    # are already in memory — and answers that. After folding it counts rows,
    # which is what the page is made of.
    candidate_count = len(items)
    items = _finalize_results(items, capped_limit)
    await _enrich_event_hits(
        session,
        items,
        project_id=project_id,
        branch_id=resolved_branch_id,
    )
    org_slug = (await project_org_slugs(session, [project_id])).get(project_id)
    if org_slug is not None:
        items = [qualify_result_routes(item, org_slug) for item in items]
    return SearchResponse(
        items=items,
        total=len(items),
        # True only when a hit was actually dropped (observed via the +1 probe
        # row). Do not add ``candidate_count >= candidate_limit``: an exact
        # 100-row match at ``limit=100`` is complete. ``window_overflowed``
        # preserves the raw overflow signal when ``group_variants`` drops the probe.
        truncated=window_overflowed or candidate_count > len(items),
        semantic_used=semantic_used,
    )


#: What ``render_default_event_name`` joins ``column=value`` segments with — the
#: name a scan writes when it has no ``event_name_format``.
_DEFAULT_NAME_SEPARATOR = " | "


@dataclasses.dataclass(frozen=True, slots=True)
class _ParsedName:
    """An event name read back through one naming rule."""

    # ``None`` for the default ``column=value | …`` grammar.
    name_format: str | None
    slots: tuple[str, ...]
    values: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class _VariantBucket:
    """Names that agree on everything but the value in slot ``position``."""

    event_type_id: uuid.UUID
    name_format: str | None
    slots: tuple[str, ...]
    position: int
    others: tuple[str, ...]

    def pattern(self) -> str:
        placeholder = self.slots[self.position]
        values = dict(zip(self.slots, self._with_placeholder(), strict=True))
        if self.name_format is None:
            return _DEFAULT_NAME_SEPARATOR.join(f"{slot}={values[slot]}" for slot in self.slots)
        # The varying slot is left out of the mapping, so it renders as its own
        # literal ``{placeholder}`` — ``apply_name_format`` keeps a missing key.
        del values[placeholder]
        return apply_name_format(self.name_format, values)[0]

    def _with_placeholder(self) -> tuple[str, ...]:
        placeholder = "{" + self.slots[self.position] + "}"
        return self.others[: self.position] + (placeholder,) + self.others[self.position :]


def _name_format_regex(name_format: str) -> regex.Pattern[str] | None:
    """Build a regex to parse placeholder values from an event name, or ``None``.

    Returns ``None`` for ambiguous formats: repeated placeholders, adjacent
    placeholders with no literal separator (``{a}{b}``), or a bare placeholder
    with no literals at all.
    """
    keys = format_keys(name_format)
    if not keys or len(set(keys)) != len(keys):
        return None
    literals = NAME_FORMAT_PATTERN.split(name_format)[::2]
    if not "".join(literals) or any(not literal for literal in literals[1:-1]):
        return None
    pattern = "(.*?)".join(re.escape(literal) for literal in literals)
    return safe_regex.compile_pattern(pattern, re.DOTALL)


def _parse_is_unambiguous(name_format: str, values: Sequence[str]) -> bool:
    """Return whether a lazy regex parse of ``name_format`` is unique.

    Rejects any parsed value containing an adjacent literal delimiter so
    ambiguous names are left ungrouped instead of misgrouped.
    """
    literals = NAME_FORMAT_PATTERN.split(name_format)[::2]
    for position, value in enumerate(values):
        for literal in (literals[position], literals[position + 1]):
            if literal and literal in value:
                return False
    return True


def _parse_default_name(name: str) -> _ParsedName | None:
    slots: list[str] = []
    values: list[str] = []
    for segment in name.split(_DEFAULT_NAME_SEPARATOR):
        slot, separator, value = segment.partition("=")
        if not separator or not slot.strip():
            return None
        slots.append(slot)
        values.append(value)
    if len(set(slots)) != len(slots):
        return None
    return _ParsedName(name_format=None, slots=tuple(slots), values=tuple(values))


def _parse_event_name(
    name: str,
    formats: Sequence[tuple[str, regex.Pattern[str]]],
) -> list[_ParsedName]:
    parsed: list[_ParsedName] = []
    default = _parse_default_name(name)
    if default is not None:
        parsed.append(default)
    for name_format, pattern in formats:
        # Lazy groups between recurring literals backtrack polynomially; a name
        # that cannot be read back in time is left ungrouped, like one of
        # another shape.
        try:
            match = safe_regex.fullmatch(pattern, name)
        except TimeoutError:
            continue
        if match is not None and _parse_is_unambiguous(name_format, match.groups()):
            parsed.append(
                _ParsedName(
                    name_format=name_format,
                    slots=tuple(format_keys(name_format)),
                    values=match.groups(),
                )
            )
    return parsed


def _fold_group(
    representative: SearchResult,
    members: Sequence[SearchResult],
    bucket: _VariantBucket,
    values: Mapping[uuid.UUID, str],
) -> SearchResult:
    pattern = bucket.pattern()
    group = SearchVariantGroup(
        key=f"{bucket.event_type_id}:{pattern}",
        pattern=pattern,
        placeholder=bucket.slots[bucket.position],
        count=len(members) + 1,
        variants=[
            SearchVariant(
                id=member.id,
                entity_id=member.entity_id,
                event_id=member.parent_event_id,
                title=member.title,
                value=values[member.id],
                route_path=member.route_path,
                score=member.score,
                confidence=member.confidence,
            )
            for member in members
        ],
    )
    # A copy, not an edit: the caller's ranked list stays what it was handed.
    # ``model_copy`` carries the private cosine / identity flags along, which the
    # second ``finalize_results`` pass reads to re-stamp the same confidence.
    return representative.model_copy(update={"variant_group": group})


def group_event_variants(
    ranked: Sequence[SearchResult],
    *,
    event_types: Mapping[uuid.UUID, uuid.UUID],
    name_formats: Iterable[str],
) -> list[SearchResult]:
    """Fold variant event hits under their highest-ranked representative.

    Variants share an ``event_type`` and parse under one rule (scan format or
    ``col=val | ...``) differing in one placeholder. Unparsed names never fold.
    Greedily picks each leader's largest unfolded group, preserving rank order.
    """
    formats = [
        (name_format, pattern)
        for name_format in dict.fromkeys(name_formats)
        if (pattern := _name_format_regex(name_format)) is not None
    ]
    buckets: dict[_VariantBucket, list[int]] = {}
    buckets_by_index: dict[int, list[_VariantBucket]] = {}
    values_by_bucket: dict[_VariantBucket, dict[uuid.UUID, str]] = {}
    for index, item in enumerate(ranked):
        if item.entity_type != "event" or item.parent_event_id is None:
            continue
        event_type_id = event_types.get(item.parent_event_id)
        if event_type_id is None:
            continue
        for parsed in _parse_event_name(item.title, formats):
            for position, value in enumerate(parsed.values):
                bucket = _VariantBucket(
                    event_type_id=event_type_id,
                    name_format=parsed.name_format,
                    slots=parsed.slots,
                    position=position,
                    others=parsed.values[:position] + parsed.values[position + 1 :],
                )
                buckets.setdefault(bucket, []).append(index)
                buckets_by_index.setdefault(index, []).append(bucket)
                values_by_bucket.setdefault(bucket, {})[item.id] = value

    folded: set[int] = set()
    groups: dict[int, tuple[_VariantBucket, list[int]]] = {}
    for index in range(len(ranked)):
        if index in folded:
            continue
        best: tuple[_VariantBucket, list[int]] | None = None
        for bucket in buckets_by_index.get(index, []):
            members = [member for member in buckets[bucket] if member not in folded]
            if best is None or len(members) > len(best[1]):
                best = (bucket, members)
        if best is None or len(best[1]) < 2:
            continue
        # `index` is the first member: an earlier unfolded member of this bucket
        # would have had at least this many to gather and folded it already.
        folded.update(best[1])
        groups[index] = best

    grouped: list[SearchResult] = []
    for index, item in enumerate(ranked):
        if index in groups:
            bucket, members = groups[index]
            grouped.append(
                _fold_group(
                    item,
                    [ranked[member] for member in members[1:]],
                    bucket,
                    values_by_bucket[bucket],
                )
            )
        elif index not in folded:
            grouped.append(item)
    return grouped


async def _group_event_variants(
    session: AsyncSession,
    ranked: list[SearchResult],
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
) -> list[SearchResult]:
    """Load what :func:`group_event_variants` needs and run it."""
    event_ids = {
        item.parent_event_id
        for item in ranked
        if item.entity_type == "event" and item.parent_event_id is not None
    }
    if len(event_ids) < 2:
        return ranked
    event_types = dict(
        (
            await session.execute(
                select(Event.id, Event.event_type_id).where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    Event.id.in_(event_ids),
                )
            )
        )
        .tuples()
        .all()
    )
    # Scan configs are project-scoped, and one grouped scan names events of many
    # types, so every format the project uses is tried on every event hit; the
    # event-type half of the rule keeps them apart.
    name_formats = (
        await session.scalars(
            select(ScanConfig.event_name_format)
            .where(
                ScanConfig.project_id == project_id,
                ScanConfig.event_name_format.is_not(None),
            )
            .distinct()
        )
    ).all()
    return group_event_variants(
        ranked,
        event_types=event_types,
        name_formats=sorted(name_format for name_format in name_formats if name_format),
    )


def qualify_result_routes(result: SearchResult, org_slug: str) -> SearchResult:
    """Return a copy of ``result`` with org-qualified ``route_path`` values.

    Stored documents keep org-less ``/p/{slug}/...`` routes: ``route_path`` is part
    of ``content_hash``, so storing the org slug would re-embed the whole corpus.
    Org slugs are immutable, so adding them at read time is exact.
    """
    group = result.variant_group
    update: dict[str, object] = {
        "route_path": qualify_project_path(org_slug, result.route_path),
    }
    if group is not None:
        update["variant_group"] = group.model_copy(
            update={
                "variants": [
                    variant.model_copy(
                        update={"route_path": qualify_project_path(org_slug, variant.route_path)}
                    )
                    for variant in group.variants
                ]
            }
        )
    return result.model_copy(update=update)


async def _project_slug(session: AsyncSession, project_id: uuid.UUID) -> str:
    project = await session.get(Project, project_id)
    if project is None:
        msg = f"Project {project_id} not found"
        raise ValueError(msg)
    return project.slug


#: Branches whose read-path index check this process has already answered.
#:
#: An entry can never become a WRONG answer: ids are ``uuid4`` and a deleted
#: project or branch never comes back, so a stale key costs two uuids of memory
#: and nothing else.
_CHECKED_BRANCH_INDEXES: set[tuple[uuid.UUID, uuid.UUID]] = set()


async def _queue_branch_reindex(project_id: uuid.UUID, branch_id: uuid.UUID) -> bool:
    """Hand one branch's rebuild to the worker; ``False`` if the enqueue failed.

    A search GET must not 500 because the enqueue failed, so the failure is
    logged and reported back, never raised at the caller.
    """
    try:
        await enqueue_now(
            REINDEX_SEARCH_BRANCH,
            str(project_id),
            str(branch_id),
        )
    except Exception:
        logger.exception(
            "Failed to queue search reindex for project %s branch %s", project_id, branch_id
        )
        return False
    return True


async def _ensure_index_exists(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
) -> None:
    """Queue a build the first time this process searches a branch with no index rows.

    The check is remembered even if the enqueue fails: a branch with no documents
    always looks unindexed, so every search would queue a rebuild. The build never
    runs inside the GET, so that first search returns no hits. The staleness sweep
    cannot cover this case: it only sees existing rows.
    """
    memo_key = (project_id, branch_id)
    if memo_key in _CHECKED_BRANCH_INDEXES:
        return
    exists = await session.scalar(
        select(SearchDocument.id)
        .where(SearchDocument.project_id == project_id, SearchDocument.branch_id == branch_id)
        .limit(1)
    )
    # The dialect check is not a test accommodation: ``reindex_branch_from_worker``
    # returns immediately on any non-postgresql bind, so publishing the message
    # from one would queue work no worker can do. Production is
    # PostgreSQL (see ``config.Settings.database_url``); a SQLite bind keeps the
    # index it gets from mutations and merges, and gets no lazy first build.
    if exists is None and _is_postgres(session):
        await _queue_branch_reindex(project_id, branch_id)
    _CHECKED_BRANCH_INDEXES.add(memo_key)


#: Stored tsvector: stemmed plus surface lexemes. Keep both legs here and in
#: ``search_query.TEXT_QUERY_EXPRESSION``: Russian Snowball over-stems some word
#: forms, and a query-only surface leg cannot reach documents stored that way.
#: ``tripl_search_surface`` also unaccents, unlike ``simple``, so ``ё`` matches.
#: Only ``title`` gets weight ``A``: a variable's ``keywords`` hold the names of
#: its bound events, so weighting them lifts the variable along with the event.
TEXT_VECTOR_EXPRESSION = """
    setweight(to_tsvector('tripl_search', coalesce(title, '')), 'A')
    || setweight(to_tsvector('tripl_search_surface', coalesce(title, '')), 'A')
    || setweight(
        to_tsvector('tripl_search', concat_ws(' ', subtitle, body, keywords)),
        'D'
    )
    || setweight(
        to_tsvector(
            'tripl_search_surface',
            concat_ws(' ', subtitle, body, keywords)
        ),
        'D'
    )
"""


async def _refresh_text_vectors(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
) -> None:
    """Fill ``text_vector`` for newly inserted rows using :data:`TEXT_VECTOR_EXPRESSION`.

    Rows kept by the incremental reindex are never recomputed, so a change to the
    expression needs a migration that rebuilds every stored vector. Otherwise old
    and new rows are indexed differently with no error.
    """
    # Only freshly inserted rows need vectorizing: rows kept by the
    # incremental reindex have an unchanged searchable text (identical
    # content_hash) and therefore still carry a valid text_vector.
    await session.execute(
        text(
            f"""
            UPDATE search_documents
            SET text_vector = {TEXT_VECTOR_EXPRESSION}
            WHERE project_id = :project_id AND branch_id = :branch_id
              AND text_vector IS NULL
            """  # no interpolation of user input; the operand is a module constant
        ),
        {"project_id": project_id, "branch_id": branch_id},
    )


async def _queue_embedding_refresh(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    *,
    ai_config: AiConfig,
) -> bool:
    """Queue the embedding of a branch's pending documents; False when it is off.

    Call it before the commit that writes those documents. No dedup key: a batch
    already running has read its rows and would swallow the ones written now.
    """
    if not ai_config.search_embeddings_enabled:
        return False
    await enqueue_in_tx(session, EMBED_SEARCH_DOCUMENTS, str(project_id), str(branch_id))
    return True
