"""Docs catalog bundle and zip import/export for Markdown files.

Exports include raw content (preserving unknown frontmatter keys) for notes visible to the
caller only. Imports skip non-``.md`` files, validate all paths, sizes, frontmatter, duplicates,
and scope caps up front (aborting with 422 on error unless ``dry_run``). Zip uploads are checked
before extraction for upload size, entry count, declared entry and total size, and compression
ratio. Each read is bounded too, because an entry can lie about its declared size.

Visibility is never exported or read from frontmatter: a new note follows its folder's
setting, else ``level``. Imports only modify, and in ``mirror`` mode delete, notes the caller
may edit. A collision with a hidden note is an error naming only the path.
"""

from __future__ import annotations

import io
import lzma
import stat
import zipfile
import zlib
from compression.zstd import ZstdError
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.doc_file import DocFile
from tripl.models.organization import Organization
from tripl.models.project import Project
from tripl.schemas.docs import (
    DocBundle,
    DocBundleFile,
    DocImportError,
    DocImportMode,
    DocImportResult,
    DocImportSkipped,
)
from tripl.services.audit import audit_service
from tripl.services.docs import docs_bundle_translations, docs_folders
from tripl.services.docs import docs_store as store
from tripl.services.docs.docs_access import (
    DocAccess,
    DocCaller,
    docs_with_access,
    require_doc_writer,
    require_org_bulk_delete,
    scope_filter,
)
from tripl.services.docs.docs_frontmatter import DocContentError, ParsedDoc, parse_frontmatter
from tripl.services.docs.docs_paths import (
    MAX_BUNDLE_BYTES,
    MAX_BUNDLE_FILES,
    MAX_FILE_BYTES,
    MAX_FILES_PER_SCOPE,
    MAX_ZIP_COMPRESSION_RATIO,
    MAX_ZIP_UPLOAD_BYTES,
    DocPathError,
    DocScope,
    content_bytes,
    normalize_doc_path,
    path_key,
)
from tripl.services.docs.docs_service import _resolve_project
from tripl.services.docs.docs_translations import MAX_TRANSLATION_BYTES

BUNDLE_FORMAT = "tripl-docs/v1"
#: Entries of any kind a zip may list, so a million empty entries cannot make
#: even the pre-extraction scan expensive.
MAX_ZIP_ENTRIES = 4 * MAX_BUNDLE_FILES


def _is_markdown(name: str) -> bool:
    return name.lower().endswith(".md")


async def export_bundle(
    session: AsyncSession, slug: str, scope: DocScope, caller: DocCaller
) -> DocBundle:
    """The scope's notes the caller can see (a hidden note is left out, uncounted)."""
    project = await _resolve_project(session, slug)
    docs = [
        doc
        for doc, _ in await docs_with_access(session, caller.user.id, scope_filter(project, scope))
    ]
    organization_slug: str | None = None
    organization = await session.get(Organization, project.organization_id)
    if organization is not None:
        organization_slug = organization.slug
    return DocBundle(
        format=BUNDLE_FORMAT,
        scope=scope,
        project_slug=project.slug,
        organization_slug=organization_slug,
        exported_at=datetime.now(UTC),
        files=[
            DocBundleFile(path=doc.path, content=doc.content, sha256=doc.content_sha256)
            for doc in docs
        ]
        + await docs_bundle_translations.export_files(session, docs),
    )


async def export_zip(
    session: AsyncSession, slug: str, scope: DocScope, caller: DocCaller
) -> tuple[bytes, str]:
    """``(zip bytes, file name)``; the name is the project's or organization's slug."""
    bundle = await export_bundle(session, slug, scope, caller)
    owner = bundle.project_slug if scope == "project" else (bundle.organization_slug or "org")
    root = f"{owner}-docs"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        # One wrapper folder, always: the importer strips the shared top folder,
        # which would otherwise be a real folder of the notes.
        for item in sorted(bundle.files, key=lambda item: item.path):
            archive.writestr(f"{root}/{item.path}", item.content.encode("utf-8"))
    return buffer.getvalue(), f"{root}.zip"


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _strip_wrapper(names: list[str]) -> str | None:
    """The single top-level folder every entry shares, if there is one."""
    tops = {name.split("/", 1)[0] for name in names}
    if len(tops) != 1 or any("/" not in name for name in names):
        return None
    return next(iter(tops))


#: What ``zipfile`` raises for damaged bytes. Its decompressors raise their own
#: types (bzip2 a bare ``OSError``), and a bad offset is a ``ValueError`` or an
#: ``OverflowError`` from the seek; one left out answers 500 instead of 422.
_DAMAGED_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    ZstdError,
    EOFError,
    OSError,
    ValueError,
    OverflowError,
)


def _read_zip_entry(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, path: str
) -> bytes | DocImportError:
    """Read one zip entry bounded by ``MAX_TRANSLATION_BYTES``, mapping corruption to an error."""
    if info.flag_bits & 0x1:
        return DocImportError(path=path, detail="password-protected zip entries are not supported")
    try:
        with archive.open(info) as handle:
            raw = handle.read(MAX_TRANSLATION_BYTES + 1)
    except RuntimeError:
        # NotImplementedError included: an unknown compression method or zip feature.
        return DocImportError(path=path, detail="unsupported zip compression method or feature")
    except _DAMAGED_ZIP_ERRORS:
        return DocImportError(path=path, detail="damaged or corrupt zip entry")
    if len(raw) > MAX_TRANSLATION_BYTES:
        return DocImportError(path=path, detail=f"larger than {MAX_TRANSLATION_BYTES // 1024} KiB")
    return raw


def parse_zip_upload(
    data: bytes, *, keep_root: bool = False
) -> tuple[list[DocBundleFile], list[DocImportSkipped], list[DocImportError]]:
    """The Markdown files of an uploaded zip, with what was skipped and what failed."""
    if len(data) > MAX_ZIP_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Zip upload is larger than {MAX_ZIP_UPLOAD_BYTES // (1024 * 1024)} MiB",
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (*_DAMAGED_ZIP_ERRORS, NotImplementedError) as exc:
        raise HTTPException(status_code=422, detail="Upload is not a valid zip file") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise HTTPException(
                status_code=413, detail=f"Zip holds more than {MAX_ZIP_ENTRIES} entries"
            )
        skipped: list[DocImportSkipped] = []
        errors: list[DocImportError] = []
        candidates: list[zipfile.ZipInfo] = []
        for info in infos:
            name = info.filename
            if info.is_dir():
                continue
            if name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1] == ".DS_Store":
                skipped.append(DocImportSkipped(path=name, reason="macOS metadata"))
            elif _is_symlink(info):
                skipped.append(DocImportSkipped(path=name, reason="symbolic link"))
            elif not _is_markdown(name):
                skipped.append(DocImportSkipped(path=name, reason="not a Markdown (.md) file"))
            else:
                candidates.append(info)
        if len(candidates) > MAX_BUNDLE_FILES:
            raise HTTPException(
                status_code=413, detail=f"Zip holds more than {MAX_BUNDLE_FILES} Markdown files"
            )
        if sum(info.file_size for info in candidates) > MAX_BUNDLE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Zip unpacks to more than {MAX_BUNDLE_BYTES // (1024 * 1024)} MiB",
            )
        wrapper = None if keep_root else _strip_wrapper([info.filename for info in candidates])
        files: list[DocBundleFile] = []
        for info in candidates:
            path = info.filename[len(wrapper) + 1 :] if wrapper else info.filename
            # A translation may be larger than a note; which a file is gets
            # decided later, and a note over MAX_FILE_BYTES is refused there.
            if info.file_size > MAX_TRANSLATION_BYTES:
                errors.append(
                    DocImportError(
                        path=path, detail=f"larger than {MAX_TRANSLATION_BYTES // 1024} KiB"
                    )
                )
                continue
            if (
                info.compress_size
                and info.file_size / info.compress_size > MAX_ZIP_COMPRESSION_RATIO
            ):
                errors.append(DocImportError(path=path, detail="compression ratio is too high"))
                continue
            raw = _read_zip_entry(archive, info, path)
            if isinstance(raw, DocImportError):
                errors.append(raw)
                continue
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                errors.append(DocImportError(path=path, detail="not valid UTF-8 text"))
                continue
            files.append(DocBundleFile(path=path, content=content.removeprefix("﻿")))
    return files, skipped, errors


def _validate(item: DocBundleFile, seen: dict[str, str]) -> tuple[str, ParsedDoc] | DocImportError:
    try:
        path = normalize_doc_path(item.path)
    except DocPathError as exc:
        return DocImportError(path=item.path, detail=str(exc))
    if path_key(path) in seen:
        return DocImportError(
            path=item.path,
            detail=f"same path as {seen[path_key(path)]} (paths are case-insensitive)",
        )
    seen[path_key(path)] = item.path
    if content_bytes(item.content) > MAX_FILE_BYTES:
        return DocImportError(path=path, detail=f"larger than {MAX_FILE_BYTES // 1024} KiB")
    if item.sha256 is not None and item.sha256.lower() != store.sha256(item.content):
        return DocImportError(path=path, detail="sha256 does not match the content")
    try:
        return path, parse_frontmatter(item.content, path)
    except DocContentError as exc:
        return DocImportError(path=path, detail=str(exc))


async def check_import_allowed(
    session: AsyncSession, slug: str, caller: DocCaller, scope: DocScope, mode: DocImportMode
) -> Project:
    """Authorize an import before reading its payload and return the resolved project.

    ``mirror`` mode on organization notes enforces :func:`require_org_bulk_delete`
    (org owner/admin browser session only) because it can delete notes.
    """
    project = await _resolve_project(session, slug)
    if mode == "mirror":
        await require_org_bulk_delete(session, caller, scope, project.organization_id, "mirror")
    else:
        await require_doc_writer(session, caller, scope, project.organization_id)
    return project


async def import_zip(
    session: AsyncSession,
    slug: str,
    scope: DocScope,
    data: bytes,
    *,
    keep_root: bool,
    mode: DocImportMode,
    dry_run: bool,
    caller: DocCaller,
) -> DocImportResult:
    await check_import_allowed(session, slug, caller, scope, mode)
    files, skipped, errors = parse_zip_upload(data, keep_root=keep_root)
    return await import_bundle(
        session,
        slug,
        scope,
        files,
        mode=mode,
        dry_run=dry_run,
        caller=caller,
        skipped=skipped,
        errors=errors,
    )


async def import_bundle(
    session: AsyncSession,
    slug: str,
    scope: DocScope,
    files: list[DocBundleFile],
    *,
    mode: DocImportMode,
    dry_run: bool,
    caller: DocCaller,
    skipped: list[DocImportSkipped] | None = None,
    errors: list[DocImportError] | None = None,
) -> DocImportResult:
    project = await check_import_allowed(session, slug, caller, scope, mode)
    user = caller.user
    if sum(content_bytes(item.content) for item in files) > MAX_BUNDLE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Bundle is larger than {MAX_BUNDLE_BYTES // (1024 * 1024)} MiB",
        )
    result = DocImportResult(
        scope=scope,
        mode=mode,
        dry_run=dry_run,
        skipped=list(skipped or []),
        errors=list(errors or []),
    )
    with_access = await docs_with_access(
        session, user.id, scope_filter(project, scope), visible_only=False
    )
    existing = {doc.path_key: doc for doc, _ in with_access}
    access: dict[str, DocAccess] = {doc.path_key: rule for doc, rule in with_access}
    files, translations, translation_errors = docs_bundle_translations.split(files, set(existing))
    result.errors.extend(translation_errors)
    seen: dict[str, str] = {}
    plan: list[tuple[str, DocBundleFile, ParsedDoc, DocFile | None]] = []
    for item in files:
        if not _is_markdown(item.path):
            result.skipped.append(
                DocImportSkipped(path=item.path, reason="not a Markdown (.md) file")
            )
            continue
        checked = _validate(item, seen)
        if isinstance(checked, DocImportError):
            result.errors.append(checked)
            continue
        path, parsed = checked
        doc = existing.get(path_key(path))
        if doc is not None and not access[doc.path_key].editable:
            result.errors.append(
                DocImportError(
                    path=path,
                    detail=(
                        "shared with you for viewing only"
                        if access[doc.path_key].readable
                        else "the path is taken"
                    ),
                )
            )
            continue
        if doc is None:
            result.created.append(path)
        elif doc.content == item.content and doc.path == path:
            result.unchanged.append(path)
            continue
        else:
            result.updated.append(path)
        plan.append((path, item, parsed, doc))
    # A mirror deletes only what the caller may edit: a note hidden from them,
    # or shared with them for viewing, is not theirs to remove.
    stale = (
        [doc for key, doc in existing.items() if key not in seen and access[key].editable]
        if mode == "mirror"
        else []
    )
    result.deleted = sorted(doc.path for doc in stale)
    stale_keys = {doc.path_key for doc in stale}
    editable_keys = {key for key in existing if access[key].editable and key not in stale_keys} | {
        path_key(path) for path, _item, _parsed, _found in plan
    }
    result.errors.extend(docs_bundle_translations.check_editable(translations, editable_keys))
    if len(existing) + len(result.created) - len(stale) > MAX_FILES_PER_SCOPE:
        result.errors.append(
            DocImportError(path="*", detail=f"a scope holds at most {MAX_FILES_PER_SCOPE} docs")
        )
    if result.errors and not dry_run:
        raise HTTPException(
            status_code=422,
            detail={"errors": [error.model_dump() for error in result.errors]},
        )
    if dry_run:
        result.translations = sorted(
            docs_bundle_translations.translation_path(existing[t.note_key].path, t.lang)
            if t.note_key in existing
            else t.item.path
            for t in translations
        )
        return result
    if not (plan or stale or translations or mode == "mirror"):
        return result

    try:
        plan_docs: list[DocFile] = []
        for path, item, parsed, found in plan:
            doc = found if found is not None else store.new_doc(project, scope, path)
            plan_docs.append(doc)
            if found is not None and found.path != path:
                doc.path = path
            await store.apply_content(
                session,
                doc,
                content=item.content,
                parsed=parsed,
                action="import",
                user=user,
                message="Imported",
            )
        written_ids = [doc.id for doc in plan_docs] + [doc.id for doc in stale]
        deleted_records = [store.deleted_record(doc) for doc in stale]
        for doc in stale:
            await session.delete(doc)
        await session.flush()
        await docs_folders.drop_orphan_folder_settings(
            session, project, scope, [doc.path for doc in stale]
        )
        kept = {key: existing[key] for key in editable_keys if key in existing}
        kept.update({doc.path_key: doc for doc in plan_docs})
        result.translations, result.translations_deleted = await docs_bundle_translations.apply(
            session, translations, kept, user_id=user.id, mirror=mode == "mirror"
        )
        if not (plan or stale or result.translations or result.translations_deleted):
            await session.rollback()
            return result
        await session.flush()
        await audit_service.record(
            session,
            user=user,
            action="doc.import",
            target_type="doc",
            target_id=None,
            target_name=f"{scope} notes",
            project=project,
            payload={
                "scope": scope,
                "mode": mode,
                "counts": {
                    "created": len(result.created),
                    "updated": len(result.updated),
                    "unchanged": len(result.unchanged),
                    "deleted": len(result.deleted),
                    "skipped": len(result.skipped),
                    "translations": len(result.translations),
                    "translations_deleted": len(result.translations_deleted),
                },
                # Every note a mirror removed, with what it held: revisions go
                # with the note, so this row is the record that it existed.
                "deleted": deleted_records,
            },
            commit=False,
        )
        await session.flush()
        await store.reindex_after_write(session, project, scope, written_ids)
    except IntegrityError as exc:
        await session.rollback()
        raise store.concurrent_write() from exc
    return result
