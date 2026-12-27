"""Search over docs catalog notes via the project's hybrid search index.

Queries ``search_service.search_project`` for ``entity_types=["doc"]`` on the
main branch (``services/search/search_doc_documents.py``) and drops stale hits
whose note was deleted. Hidden notes and excluded scopes are filtered inside
the ranking query so totals and truncation never leak hidden documents.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.doc_file import DocFile
from tripl.schemas.docs import DocSearchHit, DocSearchResponse
from tripl.services.docs import docs_store as store
from tripl.services.docs.docs_access import (
    DocCaller,
    any_scope_filter,
    scope_filter,
    visible_docs_clause,
)
from tripl.services.docs.docs_paths import DocScope
from tripl.services.docs.docs_service import _resolve_project
from tripl.services.search import search_service


async def search_docs(
    session: AsyncSession,
    slug: str,
    q: str,
    caller: DocCaller,
    *,
    scope: DocScope | None = None,
    limit: int = 20,
) -> DocSearchResponse:
    project = await _resolve_project(session, slug)
    other_scope_ids: Sequence[uuid.UUID] = ()
    if scope is not None:
        other: DocScope = "organization" if scope == "project" else "project"
        other_scope_ids = (
            await session.scalars(select(DocFile.id).where(scope_filter(project, other)))
        ).all()
    found = await search_service.search_project(
        session,
        project.slug,
        q,
        entity_types=["doc"],
        limit=limit,
        project_id=project.id,
        viewer=caller.user,
        also_exclude_doc_ids=other_scope_ids,
    )
    ids = [item.entity_id for item in found.items]
    docs: dict[object, DocFile] = {}
    if ids:
        docs = {
            doc.id: doc
            for doc in await session.scalars(
                select(DocFile).where(
                    DocFile.id.in_(ids),
                    any_scope_filter(project),
                    visible_docs_clause(caller.user.id),
                )
            )
        }
    hits: list[DocSearchHit] = []
    for item in found.items:
        doc = docs.get(item.entity_id)
        if doc is None:
            continue
        hits.append(
            DocSearchHit(
                scope=doc.scope,
                path=doc.path,
                title=doc.title,
                description=doc.description,
                tags=list(doc.tags or []),
                audience=store.as_audience(doc.audience),
                snippet=item.snippet,
                score=item.score,
                confidence=item.confidence,
            )
        )
    return DocSearchResponse(
        items=hits,
        total=len(hits),
        truncated=found.truncated,
        semantic_used=found.semantic_used,
    )
