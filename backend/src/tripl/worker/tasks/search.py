from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, or_, select, text
from sqlalchemy.orm import Session

from tripl.jobs.catalog import (
    EMBED_SEARCH_DOCUMENTS,
    REINDEX_ORG_SEARCH_DOCUMENTS,
    REINDEX_SEARCH_BRANCH,
    REINDEX_STALE_SEARCH_DOCUMENTS,
    REQUEUE_STRANDED_SEARCH_EMBEDDINGS,
)
from tripl.jobs.db import _get_sync_session
from tripl.models.project import Project
from tripl.models.search_document import SearchDocument
from tripl.services.orgs.active_org_scope import project_in_active_org
from tripl.services.search.embedding_service import can_embed, embed_texts, embedding_provenance
from tripl.services.search.search_document_base import (
    EMBED_TEXT_MAX_CHARS,
    embed_text_for,
)
from tripl.services.search.search_documents import DOCUMENT_BUILDER_VERSION
from tripl.services.search.search_service import sanitize_embedding
from tripl.services.settings import app_settings_service
from tripl.services.settings.app_settings_ai import AiConfig
from tripl.worker.exceptions import RetryTask
from tripl.worker.registry import TaskContext, worker_task
from tripl.worker.search_reindex import reindex_branch_from_worker

logger = logging.getLogger(__name__)

# Backwards-compatible alias; the recipe (and its rationale) lives in
# ``search_document_base`` so the demo fixture pipeline embeds byte-identical
# text.
_EMBED_TEXT_MAX_CHARS = EMBED_TEXT_MAX_CHARS

# Delay before retrying a batch whose embedding request failed outright.
_BATCH_RETRY_COUNTDOWN_SECONDS = 30


class _BatchEmbeddingFailedError(Exception):
    """The embedding request failed for the entire batch (network/HTTP error)."""


def _embed_text(doc: SearchDocument) -> str:
    """Build the text that gets embedded for one search document."""
    return embed_text_for(
        title=doc.title,
        subtitle=doc.subtitle,
        keywords=doc.keywords,
        body=doc.body,
    )


def _embed_documents(
    session: Session,
    docs: list[SearchDocument],
    ai_config: AiConfig,
) -> tuple[int, int]:
    """Embed a batch of search documents and return ``(embedded, failed)`` counts.

    Raises :class:`_BatchEmbeddingFailedError` when ``embed_texts`` returns empty
    so request-level failures leave rows ``pending`` for retry. Invalid vectors
    or unmatched tail rows mark only those documents ``failed``.
    """
    texts = [_embed_text(doc) for doc in docs]
    embeddings = embed_texts(texts, config=ai_config)
    if not embeddings:
        raise _BatchEmbeddingFailedError

    embedded = 0
    failed = 0
    for doc, raw_embedding in zip(docs, embeddings, strict=False):
        embedding = sanitize_embedding(raw_embedding)
        if not embedding:
            doc.embedding_status = "failed"
            failed += 1
            continue
        vector = "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"
        session.execute(
            text(
                """
                UPDATE search_documents
                SET embedding = CAST(:embedding AS vector),
                    embedding_status = 'ready',
                    embedding_model = :embedding_model,
                    updated_at = now()
                WHERE id = :document_id
                """
            ),
            {
                "embedding": vector,
                "embedding_model": embedding_provenance(ai_config),
                "document_id": doc.id,
            },
        )
        embedded += 1

    if len(embeddings) < len(docs):
        for doc in docs[len(embeddings) :]:
            doc.embedding_status = "failed"
            failed += 1
    return embedded, failed


@worker_task(EMBED_SEARCH_DOCUMENTS, bind=True)
def embed_search_documents(
    self: TaskContext,
    project_id: str,
    branch_id: str,
    limit: int = 100,
) -> dict[str, int]:
    """Embed a batch of pending search documents for one project branch."""
    session = _get_sync_session()
    try:
        # Read the owning organization's embedding config from the database.
        ai_config = app_settings_service.get_embedding_config_for_project_sync(
            session, uuid.UUID(project_id)
        )
        if not ai_config.search_embeddings_enabled:
            return {"embedded": 0, "failed": 0}
        if session.get_bind().dialect.name != "postgresql":
            return {"embedded": 0, "failed": 0}

        docs = list(
            session.execute(
                select(SearchDocument)
                .where(
                    SearchDocument.project_id == uuid.UUID(project_id),
                    SearchDocument.branch_id == uuid.UUID(branch_id),
                    SearchDocument.embedding_status == "pending",
                )
                .order_by(SearchDocument.updated_at.asc(), SearchDocument.id.asc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        if not docs:
            return {"embedded": 0, "failed": 0}

        try:
            embedded, failed = _embed_documents(session, docs, ai_config)
        except _BatchEmbeddingFailedError:
            # The whole request failed — a transient outage, rate limit or a
            # rejected payload. Do NOT mark the documents failed: leave them
            # 'pending' and retry the task so a transient failure self-heals.
            if self.request.retries >= embed_search_documents.max_retries:
                # Retries exhausted: the docs stay 'pending' so
                # ``requeue_stranded_search_embeddings`` queues them again.
                logger.warning(
                    "Search embedding batch failed after retries; "
                    "leaving %d documents pending (project=%s branch=%s)",
                    len(docs),
                    project_id,
                    branch_id,
                )
                return {"embedded": 0, "failed": 0}
            raise self.retry(countdown=_BATCH_RETRY_COUNTDOWN_SECONDS) from None

        session.commit()
        remaining = session.scalar(
            select(SearchDocument.id)
            .where(
                SearchDocument.project_id == uuid.UUID(project_id),
                SearchDocument.branch_id == uuid.UUID(branch_id),
                SearchDocument.embedding_status == "pending",
            )
            .limit(1)
        )
        if remaining is not None:
            embed_search_documents.delay(project_id, branch_id, limit)
        return {"embedded": embedded, "failed": failed}
    except RetryTask:
        raise
    except Exception:
        session.rollback()
        logger.exception("Failed to embed search documents")
        raise
    finally:
        session.close()


# How many ``(project, branch)`` pairs one sweep rebuilds, across all organizations.
# Keep it small: each rebuild reads the whole branch from the database the API
# serves from, and a builder bump makes every branch stale at once.
STALE_REINDEX_BRANCHES_PER_RUN = 2


def _stale_predicate(
    ai_config: AiConfig, *, include_unembedded: bool = False
) -> ColumnElement[bool]:
    """Return the SQL predicate for search documents that need a rebuild.

    An older ``builder_version`` is always stale. Another provenance on a ``ready`` row
    is stale only while embeddings are on, so a keyless demo keeps its vectors.
    After a settings change, ``include_unembedded`` adds the ``disabled`` and ``failed``
    rows to embed, or with embeddings off the ``pending`` rows no worker would embed.
    """
    stale: ColumnElement[bool] = SearchDocument.builder_version < DOCUMENT_BUILDER_VERSION
    if ai_config.search_embeddings_enabled:
        stale = or_(
            stale,
            and_(
                SearchDocument.embedding_status == "ready",
                or_(
                    SearchDocument.embedding_model.is_(None),
                    SearchDocument.embedding_model != embedding_provenance(ai_config),
                ),
            ),
        )
        if include_unembedded:
            stale = or_(stale, SearchDocument.embedding_status.in_(("disabled", "failed")))
    elif include_unembedded:
        stale = or_(stale, SearchDocument.embedding_status == "pending")
    return stale


def _org_project_ids(org_ids: list[uuid.UUID]) -> Any:
    return select(Project.id).where(Project.organization_id.in_(org_ids))


def _orgs_by_embedding_space(session: Session) -> dict[tuple[bool, str], list[uuid.UUID]]:
    """Group active organizations with search documents by ``(enabled, provenance)``.

    Avoids running one staleness query per organization when many inherit the
    same endpoint. Unreadable configs fail closed as embeddings off.
    """
    # A semi-join driven from projects: the planner stops at the first document
    # of each project instead of aggregating the whole search_documents table.
    org_ids = session.scalars(
        select(Project.organization_id)
        .where(exists().where(SearchDocument.project_id == Project.id), project_in_active_org())
        .distinct()
    ).all()
    groups: dict[tuple[bool, str], list[uuid.UUID]] = {}
    for org_id in sorted(org_ids, key=str):
        config = app_settings_service.get_embedding_config_sync(session, org_id=org_id)
        key = (config.search_embeddings_enabled, embedding_provenance(config))
        groups.setdefault(key, []).append(org_id)
    return groups


def _config_of_group(session: Session, org_ids: list[uuid.UUID]) -> AiConfig:
    return app_settings_service.get_embedding_config_sync(session, org_id=org_ids[0])


@worker_task(REINDEX_STALE_SEARCH_DOCUMENTS)
def reindex_stale_search_documents() -> dict[str, int]:
    """Rebuild branches with stale builder versions or embedding provenance.

    Covers working branches that scans do not touch, evaluating staleness per
    owning organization's embedding config within a shared per-run branch
    budget. Unchanged documents keep vectors whose provenance still matches.
    """
    session = _get_sync_session()
    try:
        pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
        for org_ids in _orgs_by_embedding_space(session).values():
            budget = STALE_REINDEX_BRANCHES_PER_RUN - len(pairs)
            if budget <= 0:
                break
            ai_config = _config_of_group(session, org_ids)
            rows = session.execute(
                select(SearchDocument.project_id, SearchDocument.branch_id)
                .where(
                    SearchDocument.project_id.in_(_org_project_ids(org_ids)),
                    _stale_predicate(ai_config),
                )
                .distinct()
                .limit(budget)
            ).all()
            pairs.extend((project_id, branch_id) for project_id, branch_id in rows)
        for project_id, branch_id in pairs:
            reindex_branch_from_worker(session, project_id, branch_id)
        return {"branches_reindexed": len(pairs)}
    finally:
        session.close()


@worker_task(REINDEX_ORG_SEARCH_DOCUMENTS)
def reindex_org_search_documents(org_id: str) -> dict[str, int]:
    """Queue branch reindexes for one organization after embedding settings change.

    Touches only ``org_id``'s projects and fans out one :func:`reindex_search_branch`
    task per stale branch so large organizations spread across workers.
    """
    org_uuid = uuid.UUID(org_id)
    session = _get_sync_session()
    try:
        ai_config = app_settings_service.get_embedding_config_sync(session, org_id=org_uuid)
        pairs = session.execute(
            select(SearchDocument.project_id, SearchDocument.branch_id)
            .where(
                SearchDocument.project_id.in_(_org_project_ids([org_uuid])),
                _stale_predicate(ai_config, include_unembedded=True),
            )
            .distinct()
        ).all()
        for project_id, branch_id in pairs:
            reindex_search_branch.delay(str(project_id), str(branch_id))
        return {"branches_queued": len(pairs)}
    finally:
        session.close()


@worker_task(REINDEX_SEARCH_BRANCH)
def reindex_search_branch(project_id: str, branch_id: str) -> dict[str, int]:
    """Rebuild one branch's search index off the request path.

    Queued by ``docs_store`` when an organization note changes, by
    :func:`reindex_org_search_documents`, and by the first search of a never-indexed
    branch, which the stale sweep cannot find because it only sees existing rows.
    """
    session = _get_sync_session()
    try:
        reindex_branch_from_worker(session, uuid.UUID(project_id), uuid.UUID(branch_id))
        return {"branches_reindexed": 1}
    finally:
        session.close()


# Docs stuck in `pending` longer than this are stranded: the follow-up queue
# message was lost (enqueue failed) or the batch retries
# were exhausted. The scheduled chaser below re-queues one embed task per branch.
STRANDED_EMBEDDING_MINUTES = 15


@worker_task(REQUEUE_STRANDED_SEARCH_EMBEDDINGS)
def requeue_stranded_search_embeddings() -> dict[str, int]:
    """Re-queue embedding tasks for branches with ``pending`` rows past the horizon.

    Skips fresh pending rows so in-flight batches are not double-processed, and
    checks each owning organization's embedding config via ``can_embed``.
    """
    session = _get_sync_session()
    try:
        cutoff = datetime.now(UTC) - timedelta(minutes=STRANDED_EMBEDDING_MINUTES)
        rows = session.execute(
            select(SearchDocument.project_id, SearchDocument.branch_id, Project.organization_id)
            .join(Project, Project.id == SearchDocument.project_id)
            .where(
                SearchDocument.embedding_status == "pending",
                SearchDocument.updated_at < cutoff,
                project_in_active_org(),
            )
            .distinct()
        ).all()
        enabled: dict[uuid.UUID, bool] = {}
        requeued = 0
        for project_id, branch_id, org_id in rows:
            if org_id not in enabled:
                enabled[org_id] = can_embed(
                    app_settings_service.get_embedding_config_sync(session, org_id=org_id)
                )
            if not enabled[org_id]:
                continue
            embed_search_documents.delay(str(project_id), str(branch_id))
            requeued += 1
        return {"branches_requeued": requeued}
    finally:
        session.close()
