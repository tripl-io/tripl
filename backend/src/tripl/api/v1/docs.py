"""Docs catalog routes (F22, GH #299): Markdown notes for people and AI agents.

Every route is under ``/projects/{slug}/docs`` and mounted behind the project
membership gate, so any member (viewers and read-scope keys included) reads, and
a non-member gets 404. ``?scope=project|organization`` picks the project's own
notes or its organization's. Writes carry ``WriteCaller`` (the editor gate); the services add the
organization rules for organization notes (``services.docs.docs_access``).

Every read also honours each note's visibility (F24, GH #308): a note the caller
cannot see is absent from the tree, search, back-links and exports, and a direct
read answers 404 — except to an organization owner or admin, whose read is an
audited break-glass (``doc.break_glass_read``) and never lists anything. API keys
act as the user who minted them, so the CLI and the MCP server see exactly what
their user sees. ``.../file/sharing`` and ``.../folder/sharing`` read and change
who a note or folder is shared with.
"""

import uuid
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)

from tripl.api.deps import CurrentUserDep, EditorUserDep, SessionDep
from tripl.middleware.rate_limit import doc_link_suggestions_rate_limiter, retry_after_for_key
from tripl.schemas.docs import (
    DocBacklinksResponse,
    DocBundle,
    DocFileResponse,
    DocFolderDeleteResponse,
    DocImportMode,
    DocImportRequest,
    DocImportResult,
    DocLanguageDefaults,
    DocLanguageDefaultsUpdate,
    DocLinkKind,
    DocLinkResolution,
    DocLinkSuggestionsResponse,
    DocMoveRequest,
    DocMoveResponse,
    DocRestoreRequest,
    DocRevisionDetail,
    DocRevisionListResponse,
    DocSearchResponse,
    DocSharingResponse,
    DocSharingUpdate,
    DocTranslateRequest,
    DocTranslationRevisionDetail,
    DocTranslationRevisionSummary,
    DocTranslationSummary,
    DocTranslationWrite,
    DocTreeResponse,
    DocWriteRequest,
    DocWriteResponse,
)
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.docs import (
    docs_bundle,
    docs_revisions,
    docs_search,
    docs_service,
    docs_sharing,
    docs_translations,
)
from tripl.services.docs.docs_access import DocCaller
from tripl.services.docs.docs_link_suggestions import MAX_SUGGESTIONS
from tripl.services.docs.docs_paths import MAX_ZIP_UPLOAD_BYTES, DocScope

router = APIRouter(prefix="/projects/{slug}/docs", tags=["docs"])

ScopeQuery = Annotated[
    DocScope, Query(description="Whose notes: the project's or its organization's.")
]
PathQuery = Annotated[
    str, Query(min_length=1, max_length=1024, description="The note's path, e.g. guides/setup.md")
]
FolderQuery = Annotated[str, Query(min_length=1, max_length=1024, description="A folder prefix.")]
LangQuery = Annotated[
    str, Query(min_length=1, max_length=64, description="A translation's language, e.g. en")
]
LangReadQuery = Annotated[
    str | None,
    Query(
        max_length=64,
        description=(
            "Which language to read: a code such as `en` for that stored translation, "
            "`original` for the original, or nothing for the project's agent default "
            "(the original when that translation is missing or behind it)."
        ),
    ),
]
MAX_LINK_REFS = 200


def _read_caller(request: Request, user: CurrentUserDep) -> DocCaller:
    return DocCaller.from_request_state(user, request.state)


def _write_caller(request: Request, user: EditorUserDep) -> DocCaller:
    return DocCaller.from_request_state(user, request.state)


ReadCaller = Annotated[DocCaller, Depends(_read_caller)]
WriteCaller = Annotated[DocCaller, Depends(_write_caller)]


@router.get("", response_model=DocTreeResponse)
async def list_docs(session: SessionDep, slug: str, caller: ReadCaller) -> DocTreeResponse:
    return await docs_service.list_tree(session, slug, caller)


@router.get("/file", response_model=DocFileResponse)
async def read_doc(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    caller: ReadCaller,
    lang: LangReadQuery = None,
) -> DocFileResponse:
    return await docs_service.read_file(session, slug, scope, path, caller, lang=lang)


@router.get("/file/sharing", response_model=DocSharingResponse)
async def read_doc_sharing(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    caller: ReadCaller,
) -> DocSharingResponse:
    """Who the note is shared with. 404 for a note the caller cannot see."""
    return await docs_sharing.get_file_sharing(session, slug, scope, path, caller)


@router.put("/file/sharing", response_model=DocSharingResponse)
async def update_doc_sharing(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    body: DocSharingUpdate,
    caller: WriteCaller,
) -> DocSharingResponse:
    """Change the note's visibility and shares: its author, or an org owner/admin."""
    return await docs_sharing.update_file_sharing(session, slug, scope, path, body, caller)


@router.get("/folder/sharing", response_model=DocSharingResponse)
async def read_folder_sharing(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: FolderQuery,
    caller: ReadCaller,
) -> DocSharingResponse:
    """A folder's setting, inherited by the notes under it that do not override it."""
    return await docs_sharing.get_folder_sharing(session, slug, scope, path, caller)


@router.put("/folder/sharing", response_model=DocSharingResponse)
async def update_folder_sharing(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: FolderQuery,
    body: DocSharingUpdate,
    caller: WriteCaller,
) -> DocSharingResponse:
    """Set (or, with ``inherited: true``, clear) a folder's visibility and shares."""
    return await docs_sharing.update_folder_sharing(session, slug, scope, path, body, caller)


@router.put("/file", response_model=DocWriteResponse)
async def write_doc(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    body: DocWriteRequest,
    caller: WriteCaller,
) -> DocWriteResponse:
    return await docs_service.write_file(session, slug, scope, path, body, caller)


@router.delete("/file", status_code=status.HTTP_204_NO_CONTENT)
async def delete_doc(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    caller: WriteCaller,
) -> Response:
    await docs_service.delete_file(session, slug, scope, path, caller)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/folder", response_model=DocFolderDeleteResponse)
async def delete_doc_folder(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: FolderQuery,
    caller: WriteCaller,
) -> DocFolderDeleteResponse:
    deleted = await docs_service.delete_folder(session, slug, scope, path, caller)
    return DocFolderDeleteResponse(deleted=deleted)


@router.post("/move", response_model=DocMoveResponse)
async def move_doc(
    session: SessionDep,
    slug: str,
    body: DocMoveRequest,
    caller: WriteCaller,
) -> DocMoveResponse:
    return await docs_service.move(session, slug, body, caller)


@router.get("/revisions", response_model=DocRevisionListResponse)
async def list_doc_revisions(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    caller: ReadCaller,
) -> DocRevisionListResponse:
    return await docs_revisions.list_revisions(session, slug, scope, path, caller)


@router.get("/revisions/{revision_id}", response_model=DocRevisionDetail)
async def get_doc_revision(
    session: SessionDep,
    slug: str,
    revision_id: uuid.UUID,
    caller: ReadCaller,
) -> DocRevisionDetail:
    return await docs_revisions.get_revision(session, slug, revision_id, caller)


@router.post("/revisions/{revision_id}/restore", response_model=DocWriteResponse)
async def restore_doc_revision(
    session: SessionDep,
    slug: str,
    revision_id: uuid.UUID,
    body: DocRestoreRequest,
    caller: WriteCaller,
) -> DocWriteResponse:
    return await docs_revisions.restore_revision(session, slug, revision_id, body.message, caller)


@router.get("/search", response_model=DocSearchResponse)
async def search_docs(
    session: SessionDep,
    slug: str,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    caller: ReadCaller,
    scope: Annotated[DocScope | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> DocSearchResponse:
    return await docs_search.search_docs(session, slug, q, caller, scope=scope, limit=limit)


@router.get("/backlinks", response_model=DocBacklinksResponse)
async def doc_backlinks(
    session: SessionDep,
    slug: str,
    caller: ReadCaller,
    kind: DocLinkKind,
    # FreeTextFilter: both bind straight into a Postgres parameter, where a NUL
    # is a 500. The guard runs before min_length, so ?name=%00 answers 422.
    name: Annotated[FreeTextFilter, Query(min_length=1, max_length=500)],
    qualifier: Annotated[FreeTextFilter | None, Query(max_length=500)] = None,
) -> DocBacklinksResponse:
    """Notes linking to ``kind:name`` that the caller can see.

    ``name`` is the entity's name, or its id for ``doc`` (the note's "Linked
    from"), ``alert_rule`` and ``user``.
    """
    return await docs_service.backlinks(session, slug, kind, name, qualifier or None, caller)


@router.get("/links", response_model=list[DocLinkResolution])
async def resolve_doc_links(
    session: SessionDep,
    slug: str,
    caller: ReadCaller,
    ref: Annotated[
        list[str],
        Query(
            max_length=MAX_LINK_REFS,
            description=(
                "kind:target (repeatable). kind is event, event-type, field, doc, "
                "variable, metric, alert-rule, branch, scan, data-source or user; "
                "doc, alert-rule and user take an id."
            ),
        ),
    ],
) -> list[DocLinkResolution]:
    """Resolve references as the caller reads them (a note they cannot see is ``unavailable``)."""
    return await docs_service.resolve_refs(session, slug, ref, caller)


@router.get("/link-suggestions", response_model=DocLinkSuggestionsResponse)
async def doc_link_suggestions(
    session: SessionDep,
    slug: str,
    caller: ReadCaller,
    # FreeTextFilter: a NUL is stripped before it can reach a Postgres parameter.
    q: Annotated[FreeTextFilter, Query(max_length=200)] = "",
    kind: Annotated[
        DocLinkKind | None,
        Query(description="Only this kind; the editor passes it once '[[kind:' is typed."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_SUGGESTIONS)] = 10,
) -> DocLinkSuggestionsResponse:
    """The note editor's link and @mention picker.

    Candidates the caller may link to: notes they can see, members of the
    project's organization, and the project's plan entities, alert rules,
    branches, scans and data sources. ``insert`` is the reference text to put
    in the note. Rate-limited per user (``doc_link_suggestions_rate_limiter``).
    """
    retry_after = await retry_after_for_key(doc_link_suggestions_rate_limiter, str(caller.user.id))
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests; please retry shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    items = await docs_service.link_suggestions(session, slug, caller, q=q, kind=kind, limit=limit)
    return DocLinkSuggestionsResponse(items=items)


@router.get(
    "/export",
    response_model=DocBundle,
    responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def export_docs(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    caller: ReadCaller,
    format: Annotated[Literal["json", "zip"], Query()] = "json",
) -> DocBundle | Response:
    if format == "zip":
        data, filename = await docs_bundle.export_zip(session, slug, scope, caller)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return await docs_bundle.export_bundle(session, slug, scope, caller)


@router.post("/import", response_model=DocImportResult)
async def import_docs(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    body: DocImportRequest,
    caller: WriteCaller,
    mode: Annotated[DocImportMode, Query()] = "merge",
    dry_run: Annotated[bool, Query()] = False,
) -> DocImportResult:
    return await docs_bundle.import_bundle(
        session,
        slug,
        scope,
        body.files,
        mode=mode,
        dry_run=dry_run,
        caller=caller,
    )


@router.post("/import/zip", response_model=DocImportResult)
async def import_docs_zip(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    file: Annotated[UploadFile, File(description="A zip of .md files.")],
    caller: WriteCaller,
    mode: Annotated[DocImportMode, Query()] = "merge",
    dry_run: Annotated[bool, Query()] = False,
    keep_root: Annotated[bool, Query()] = False,
) -> DocImportResult:
    # One byte past the limit is enough for the parser to answer 413.
    data = await file.read(MAX_ZIP_UPLOAD_BYTES + 1)
    return await docs_bundle.import_zip(
        session,
        slug,
        scope,
        data,
        keep_root=keep_root,
        mode=mode,
        dry_run=dry_run,
        caller=caller,
    )


# ── Translations ──────────────────────────────────────────────────────────────


@router.post(
    "/translations",
    response_model=DocTranslationSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
async def translate_doc(
    session: SessionDep,
    slug: str,
    body: DocTranslateRequest,
    caller: WriteCaller,
) -> DocTranslationSummary:
    """Translate the note with the organization's AI model, once; the text is stored.

    ``language`` is a code or a name ("German", "немецкий"). The run happens in
    the background: the answer is ``pending``, and the note's ``translations``
    say when it is ``ready`` or ``failed``. A translation someone has edited is
    only replaced with ``overwrite`` (409 ``translation_edited`` otherwise).
    """
    return await docs_translations.request_translation(session, slug, body, caller)


@router.put("/translations", response_model=DocTranslationSummary)
async def write_doc_translation(
    session: SessionDep,
    slug: str,
    body: DocTranslationWrite,
    caller: WriteCaller,
) -> DocTranslationSummary:
    """Save a translation's text by hand (creates it when the note has none in ``lang``)."""
    return await docs_translations.write_translation(session, slug, body, caller)


@router.delete("/translations", status_code=status.HTTP_204_NO_CONTENT)
async def delete_doc_translation(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    lang: LangQuery,
    caller: WriteCaller,
) -> Response:
    await docs_translations.delete_translation(session, slug, scope, path, lang, caller)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/translations/revisions", response_model=list[DocTranslationRevisionSummary])
async def list_doc_translation_revisions(
    session: SessionDep,
    slug: str,
    scope: ScopeQuery,
    path: PathQuery,
    lang: LangQuery,
    caller: ReadCaller,
) -> list[DocTranslationRevisionSummary]:
    return await docs_translations.list_revisions(session, slug, scope, path, lang, caller)


@router.get("/translations/revisions/{revision_id}", response_model=DocTranslationRevisionDetail)
async def get_doc_translation_revision(
    session: SessionDep,
    slug: str,
    revision_id: uuid.UUID,
    scope: ScopeQuery,
    path: PathQuery,
    caller: ReadCaller,
) -> DocTranslationRevisionDetail:
    return await docs_translations.get_revision(session, slug, scope, path, revision_id, caller)


@router.post("/translations/revisions/{revision_id}/restore", response_model=DocTranslationSummary)
async def restore_doc_translation_revision(
    session: SessionDep,
    slug: str,
    revision_id: uuid.UUID,
    scope: ScopeQuery,
    path: PathQuery,
    caller: WriteCaller,
) -> DocTranslationSummary:
    return await docs_translations.restore_revision(session, slug, scope, path, revision_id, caller)


@router.get("/languages", response_model=DocLanguageDefaults)
async def get_doc_languages(
    session: SessionDep, slug: str, _current_user: CurrentUserDep
) -> DocLanguageDefaults:
    """The project's default languages: what agents get, and what the app opens for people."""
    return await docs_translations.get_language_defaults(session, slug)


@router.put("/languages", response_model=DocLanguageDefaults)
async def update_doc_languages(
    session: SessionDep,
    slug: str,
    body: DocLanguageDefaultsUpdate,
    caller: WriteCaller,
) -> DocLanguageDefaults:
    """Set both defaults: a code or a name each, empty or null for the original."""
    return await docs_translations.update_language_defaults(session, slug, body, caller)
