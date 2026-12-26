"""Search documents for docs catalog notes (F22, GH #299).

A project's index carries its own notes and its organization's. Notes are not
plan-branched, so, like metrics and fact tables, every branch's index holds a
copy; ``search_documents.build_documents`` appends these at the end.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.doc_file import DocFile, DocLink
from tripl.models.project import Project
from tripl.services.docs.docs_access import any_scope_filter
from tripl.services.docs.docs_frontmatter import split_frontmatter
from tripl.services.docs.docs_links import ID_KINDS, rewrite_links_as_text
from tripl.services.projects.project_links import legacy_project_path
from tripl.services.search.search_document_base import BuiltDocument, _join, _spaced_identifiers

#: How much of a note's body is indexed. The embed text is capped separately
#: (``EMBED_TEXT_MAX_CHARS``); this keeps the stored tsvector bounded too.
DOC_BODY_MAX_CHARS = 20_000


def _body(content: str) -> str:
    _yaml, body = split_frontmatter(content)
    return rewrite_links_as_text(body)[:DOC_BODY_MAX_CHARS]


async def build_doc_documents(
    session: AsyncSession, project_id: uuid.UUID, slug: str
) -> list[BuiltDocument]:
    project = await session.get(Project, project_id)
    if project is None:
        return []
    docs = list(
        await session.scalars(
            select(DocFile)
            .where(any_scope_filter(project))
            .order_by(DocFile.organization_id.is_not(None), DocFile.path_key)
        )
    )
    if not docs:
        return []
    link_targets: dict[uuid.UUID, list[str]] = {}
    # Names only: a note, alert rule or person is linked by id, which is noise
    # to the index (and a note's id must not carry its title anywhere).
    rows = await session.execute(
        select(DocLink.doc_file_id, DocLink.target)
        .where(
            DocLink.doc_file_id.in_([doc.id for doc in docs]),
            DocLink.kind.not_in(sorted(ID_KINDS)),
        )
        .order_by(DocLink.doc_file_id, DocLink.kind, DocLink.target)
    )
    for doc_id, target in rows:
        link_targets.setdefault(doc_id, []).append(target)

    documents: list[BuiltDocument] = []
    for doc in docs:
        segments = [
            segment[:-3] if segment.lower().endswith(".md") else segment
            for segment in doc.path.split("/")
        ]
        documents.append(
            BuiltDocument(
                entity_type="doc",
                entity_id=doc.id,
                parent_event_id=None,
                title=doc.title,
                subtitle=doc.location,
                description=doc.description,
                body=_body(doc.content),
                keywords=_join(
                    [
                        " ".join(doc.tags or []),
                        " ".join(segments),
                        _spaced_identifiers(segments),
                        " ".join(link_targets.get(doc.id, [])),
                        doc.audience,
                    ]
                ),
                route_path=legacy_project_path(slug, f"/docs/{doc.scope}/{doc.path}"),
            )
        )
    return documents
