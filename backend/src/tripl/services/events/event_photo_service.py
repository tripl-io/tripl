from __future__ import annotations

import logging
import mimetypes
import re
import uuid
from collections.abc import Iterable
from urllib.parse import quote, urlsplit

from fastapi import HTTPException, UploadFile
from sqlalchemy import ColumnElement, exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.config import refused_photo_mime, settings
from tripl.models.domain_enums import EventPhotoKind
from tripl.models.event import Event
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.plan_branch import BranchKind, BranchStatus
from tripl.models.user import User
from tripl.services.notifications import notification_announce, subscription_service
from tripl.services.notifications.mentions import excerpt, mentioned_user_ids
from tripl.services.orgs.photo_storage_service import (
    PhotoPolicy,
    driver_for_blob,
    ensure_config_row,
    operator_policy,
    policy_for_project,
)
from tripl.services.plan import main_plan_policy
from tripl.services.plan.plan_branch_locks import hold_branch_for_plan_write
from tripl.services.projects import project_access
from tripl.services.projects.project_links import project_link
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.storage import PhotoStorage, driver_for_config, storage_for

logger = logging.getLogger(__name__)

PHOTO_KIND_PHOTO = EventPhotoKind.photo.value
PHOTO_KIND_FIGMA = EventPhotoKind.figma.value

# Canonical figma.com URLs only — narrow on purpose so we don't render
# arbitrary cross-origin iframes for users. The whole URL is checked, not a
# prefix: it is stored verbatim, linked as "Open in Figma" and passed to
# Figma's embed endpoint.
_FIGMA_HOSTS = frozenset({"figma.com", "www.figma.com"})
_FIGMA_FILE_KINDS = frozenset({"file", "proto", "design", "board"})
_FIGMA_KEY = re.compile(r"[A-Za-z0-9_-]+")
# The ASCII characters RFC 3986 never allows unencoded. Checked on the raw
# string: ``urlsplit`` silently drops tabs and newlines.
_URL_UNSAFE_CHARS = frozenset('"<>\\^`{|}')

#: Ceilings that no real plan comes near and that keep one event's rows (and a
#: public demo's) from growing without bound: attachments (images and Figma
#: frames) per event, comments per attachment thread.
MAX_ATTACHMENTS_PER_EVENT = 50
MAX_COMMENTS_PER_PHOTO = 500

# Prefix of legacy keys and of uploads with no organization. An organization's
# uploads go under ``orgs/{org_id}/events/`` in whichever store it uses, the
# operator's included (``photo_storage_service.org_key_prefix``). The orphan
# sweep lists only these prefixes, because a bucket may hold objects tripl did
# not write.
PHOTO_KEY_PREFIX = "events/"

#: One stored blob: ``(storage_backend, storage_key, storage_config_id)``.
#: ``storage_config_id`` is ``None`` for the operator's store.
BlobRef = tuple[str, str, uuid.UUID | None]

_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

_JPEG_MAGIC = (b"\xff\xd8\xff",)
#: The leading bytes each common image type starts with (WebP, a RIFF
#: container, is checked in ``content_matches_type``). An upload declaring
#: one of these types must start with one of these signatures, so arbitrary
#: bytes cannot be stored, and later served, as ``image/png``. Types an operator adds
#: beyond these (``image/avif``...) are stored unchecked; the download is served
#: with ``nosniff`` and a sandboxing policy either way.
_MAGIC_BY_MIME: dict[str, tuple[bytes, ...]] = {
    "image/jpeg": _JPEG_MAGIC,
    "image/jpg": _JPEG_MAGIC,
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}
_DETECTABLE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
# ``image/jpg`` is a common non-standard spelling an allow-list may hold instead.
_ALIASES_BY_TYPE: dict[str, tuple[str, ...]] = {"image/jpeg": ("image/jpeg", "image/jpg")}

#: Served with every photo the API streams. ``sandbox`` gives a document opened
#: from the URL an opaque origin with scripts off, ``default-src 'none'`` lets
#: it load nothing; an ``<img>`` showing the photo is unaffected. The inline
#: styles are the browser's own image viewer.
DOWNLOAD_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"

_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def _policy(policy: PhotoPolicy | None) -> PhotoPolicy:
    return policy if policy is not None else operator_policy()


def max_size_mb(policy: PhotoPolicy | None = None) -> int:
    """Return the per-file upload limit in MiB used by ``read_upload``.

    Uses ``policy`` when supplied (the organization's policy), else the operator default.
    """
    return _policy(policy).max_size_mb


def _max_size_bytes(policy: PhotoPolicy | None = None) -> int:
    return _policy(policy).max_size_bytes


# Room for the multipart framing around the one file part: boundaries, part
# headers, the filename. Generous on purpose — the body cap exists to stop a
# multi-gigabyte request, not to police the last kilobyte; the exact limit is
# applied to the file itself by ``read_upload``.
_MULTIPART_OVERHEAD_BYTES = 1024 * 1024


def upload_body_limit_bytes() -> int:
    """The most an upload REQUEST may carry: the OPERATOR's file limit plus framing.

    The operator's, not an organization's: the body limit is applied before any
    organization is known, and an organization may only lower its own cap.
    """
    return _max_size_bytes() + _MULTIPART_OVERHEAD_BYTES


def upload_too_large(policy: PhotoPolicy | None = None) -> HTTPException:
    return HTTPException(
        status_code=413,
        detail=f"File too large (max {max_size_mb(policy)} MB)",
    )


def check_upload_content_type(content_type: str, policy: PhotoPolicy | None = None) -> str:
    """The upload's content type, normalised — or 415 when it is not allowed."""
    allowed = set(_policy(policy).allowed_mime)
    normalized_ct = (content_type or "").lower().split(";", 1)[0].strip()
    if normalized_ct not in allowed or refused_photo_mime([normalized_ct]):
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported content type {content_type!r}. Allowed: {sorted(allowed)}",
        )
    return normalized_ct


def content_matches_type(data: bytes, content_type: str) -> bool:
    """Whether ``data`` starts the way files of ``content_type`` do.

    True for a type with no signature on record. No decoding: the leading bytes
    only, which is enough to refuse a file that is not the declared image.
    """
    if content_type == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    signatures = _MAGIC_BY_MIME.get(content_type)
    if signatures is None:
        return True
    return any(data.startswith(signature) for signature in signatures)


def detected_image_type(data: bytes) -> str | None:
    """The signature-table type ``data`` starts with, or ``None`` when it has none."""
    for content_type in _DETECTABLE_TYPES:
        if content_matches_type(data, content_type):
            return content_type
    return None


def check_upload_content(data: bytes, content_type: str, policy: PhotoPolicy | None = None) -> str:
    """Return the MIME type to store under, or raise 415 if bytes match no allowed image.

    Browsers guess MIME from the file extension, so valid image bytes of a
    different allowed type are stored under the detected type instead.
    """
    if content_matches_type(data, content_type):
        return content_type
    detected = detected_image_type(data)
    if detected is not None:
        allowed = set(_policy(policy).allowed_mime)
        for candidate in _ALIASES_BY_TYPE.get(detected, (detected,)):
            if candidate in allowed:
                return candidate
    raise HTTPException(
        status_code=415,
        detail=f"The file's content is not {content_type}",
    )


async def org_attachment_bytes(session: AsyncSession, org_id: uuid.UUID | None) -> int:
    """Bytes of attachment blobs stored for organization ``org_id``.

    Counted per blob, not per row: a branch twin shares its main photo's blob
    (and its size), so a plan with many branches is not charged once per
    branch. ``None`` is the operator's legacy ``events/`` keys.
    """
    owner = (
        EventPhoto.storage_org_id.is_(None)
        if org_id is None
        else EventPhoto.storage_org_id == org_id
    )
    blobs = (
        select(func.max(EventPhoto.size_bytes).label("size_bytes"))
        .where(owner, EventPhoto.kind == PHOTO_KIND_PHOTO, EventPhoto.storage_key.is_not(None))
        .group_by(EventPhoto.storage_backend, EventPhoto.storage_key, EventPhoto.storage_config_id)
        .subquery()
    )
    total = await session.scalar(select(func.coalesce(func.sum(blobs.c.size_bytes), 0)))
    return int(total or 0)


async def _ensure_quota_room(session: AsyncSession, org_id: uuid.UUID | None, size: int) -> None:
    """413 when storing ``size`` more bytes would take the organization past its quota.

    Uploads of one organization are serialised from this check to their commit,
    so concurrent uploads cannot each see the same room and overshoot together.
    SQLite (tests) has no advisory locks and serialises writers anyway.
    """
    quota_mb = settings.photo_org_quota_mb
    if quota_mb <= 0:
        return
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"event_photo_quota:{org_id or 'operator'}"},
        )
    used = await org_attachment_bytes(session, org_id)
    if used + size > quota_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Attachment storage quota reached: the organization's quota is "
                f"{quota_mb} MB and {used / (1024 * 1024):.1f} MB is in use. "
                "Delete attachments you no longer need, or ask the operator to raise it."
            ),
        )


async def read_upload(file: UploadFile, policy: PhotoPolicy | None = None) -> bytes:
    """Read uploaded bytes while rejecting disallowed types or oversized files early.

    Validates content type and Starlette's spooled ``file.size`` first, then
    reads at most ``limit + 1`` bytes so oversized uploads never buffer in memory.
    """
    check_upload_content_type(file.content_type or "", policy)
    limit = _max_size_bytes(policy)
    if file.size is not None and file.size > limit:
        raise upload_too_large(policy)
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise upload_too_large(policy)
    return data


def _resolve_extension(content_type: str, filename: str) -> str:
    ext = _EXT_BY_MIME.get(content_type.lower())
    if ext:
        return ext
    guess = mimetypes.guess_extension(content_type) or ""
    if guess:
        return guess
    # Last resort: trust the original filename's suffix if present.
    _, dot, tail = filename.rpartition(".")
    if dot and 1 <= len(tail) <= 8 and tail.isalnum():
        return f".{tail.lower()}"
    return ""


async def _get_event(session: AsyncSession, slug: str, event_id: uuid.UUID) -> Event:
    project_id = await resolve_project_id(session, slug)
    row = await session.execute(
        select(Event).where(Event.id == event_id, Event.project_id == project_id)
    )
    event = row.scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


async def _get_plan_writable_event(
    session: AsyncSession, slug: str, event_id: uuid.UUID, actor_id: uuid.UUID | None
) -> Event:
    """Return the event after locking its branch ``FOR SHARE``, or 409 if read-only.

    Locks ``event.branch_id`` until commit to serialize plan-content writes
    against merges. Splits ``main`` by ``BranchKind`` first (main stores
    ``status="merged"``) for ``main_plan_policy``; merged/closed branches 409.
    """
    event = await _get_event(session, slug, event_id)
    branch = await hold_branch_for_plan_write(session, event.branch_id)
    if branch is None:
        return event
    if branch.kind == BranchKind.main.value:
        await main_plan_policy.refuse_a_blocked_main_write(session, event.project_id, actor_id)
        return event
    if branch.status == BranchStatus.merged.value:
        raise HTTPException(
            status_code=409, detail=f"Branch '{branch.name}' is merged, so its plan is read-only"
        )
    if branch.status == BranchStatus.closed.value:
        raise HTTPException(
            status_code=409,
            detail=f"Branch '{branch.name}' is closed; reopen it before editing its plan",
        )
    return event


async def policy_for_slug(session: AsyncSession, slug: str) -> PhotoPolicy:
    """The photo policy of the organization that owns the project ``slug`` names."""
    return await policy_for_project(session, await resolve_project_id(session, slug))


async def list_photos(session: AsyncSession, slug: str, event_id: uuid.UUID) -> list[EventPhoto]:
    event = await _get_event(session, slug, event_id)
    rows = await session.execute(
        select(EventPhoto)
        .where(EventPhoto.event_id == event.id)
        .order_by(EventPhoto.sort_order.asc(), EventPhoto.created_at.asc())
    )
    return list(rows.scalars().all())


async def _ensure_attachment_room(session: AsyncSession, event: Event) -> None:
    held = await session.scalar(
        select(func.count()).select_from(EventPhoto).where(EventPhoto.event_id == event.id)
    )
    if int(held or 0) >= MAX_ATTACHMENTS_PER_EVENT:
        raise HTTPException(
            status_code=409,
            detail=f"An event holds at most {MAX_ATTACHMENTS_PER_EVENT} attachments",
        )


async def upload_photo(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    *,
    data: bytes,
    content_type: str,
    original_filename: str,
    uploaded_by_user_id: uuid.UUID | None,
    policy: PhotoPolicy | None = None,
) -> EventPhoto:
    """Store an uploaded photo using its organization's storage and limits.

    Resolves ``policy`` from ``slug`` when omitted. Writes under
    ``{policy.key_prefix}{event_id}/{photo_id}{ext}`` and records the
    organization and storage config version on the row.
    """
    if policy is None:
        policy = await policy_for_slug(session, slug)
    normalized_ct = check_upload_content_type(content_type, policy)
    if not data:
        raise HTTPException(status_code=422, detail="Empty upload")
    if len(data) > policy.max_size_bytes:
        raise upload_too_large(policy)
    normalized_ct = check_upload_content(data, normalized_ct, policy)

    event = await _get_plan_writable_event(session, slug, event_id, uploaded_by_user_id)
    await _ensure_attachment_room(session, event)
    await _ensure_quota_room(session, policy.org_id, len(data))
    storage = driver_for_config(policy.storage)
    storage_config_id = await ensure_config_row(session, policy.storage)

    photo_id = uuid.uuid4()
    ext = _resolve_extension(normalized_ct, original_filename)
    storage_key = f"{policy.key_prefix}{event.id}/{photo_id}{ext}"

    await storage.save(storage_key, data, normalized_ct)

    next_order = await session.scalar(
        select(func.coalesce(func.max(EventPhoto.sort_order), -1) + 1).where(
            EventPhoto.event_id == event.id
        )
    )

    photo = EventPhoto(
        id=photo_id,
        project_id=event.project_id,
        event_id=event.id,
        uploaded_by_user_id=uploaded_by_user_id,
        original_filename=original_filename[:500],
        content_type=normalized_ct,
        size_bytes=len(data),
        storage_backend=storage.backend_name,
        storage_key=storage_key,
        storage_org_id=policy.org_id,
        storage_config_id=storage_config_id,
        sort_order=int(next_order or 0),
    )
    session.add(photo)
    try:
        await session.commit()
    except Exception:
        # If the DB write fails after the upload, best-effort clean the
        # orphaned object so the bucket / filesystem doesn't accumulate
        # leaked files. Deliberately swallowed here, where ``delete_photo``
        # lets a failed delete raise: the caller needs the original DB error,
        # not a cleanup failure raised on top of it. A failed cleanup leaves
        # one unreferenced blob, which is why it is logged rather than ignored.
        try:
            await storage.delete(storage_key)
        except Exception:
            logger.exception("Failed to clean up orphaned photo object %s", storage_key)
        raise
    await session.refresh(photo)
    return photo


async def get_photo(
    session: AsyncSession, slug: str, event_id: uuid.UUID, photo_id: uuid.UUID
) -> EventPhoto:
    return await _photo_on(session, await _get_event(session, slug, event_id), photo_id)


async def _photo_on(session: AsyncSession, event: Event, photo_id: uuid.UUID) -> EventPhoto:
    row = await session.execute(
        select(EventPhoto).where(
            EventPhoto.id == photo_id,
            EventPhoto.event_id == event.id,
        )
    )
    photo = row.scalar_one_or_none()
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo not found")
    return photo


def same_store_clause(config_id: uuid.UUID | None) -> ColumnElement[bool]:
    """``storage_config_id`` equals ``config_id`` (``IS NULL`` for the operator's store)."""
    if config_id is None:
        return EventPhoto.storage_config_id.is_(None)
    return EventPhoto.storage_config_id == config_id


async def _blob_is_referenced(
    session: AsyncSession,
    *,
    storage_backend: str | None,
    storage_key: str | None,
    storage_config_id: uuid.UUID | None,
    other_than: uuid.UUID | None = None,
) -> bool:
    """Return whether any attachment row (aside from ``other_than``) points at this blob.

    Branch copies and merges share blobs without copying objects, so this check
    is global across projects and events. Keyed by
    ``(storage_backend, storage_key, storage_config_id)``.
    """
    clauses = [
        EventPhoto.storage_backend == storage_backend,
        EventPhoto.storage_key == storage_key,
        same_store_clause(storage_config_id),
    ]
    if other_than is not None:
        clauses.append(EventPhoto.id != other_than)
    return bool(await session.scalar(select(exists().where(*clauses))))


async def _blob_referenced_elsewhere(session: AsyncSession, photo: EventPhoto) -> bool:
    """Whether any OTHER attachment row still points at this photo's blob."""
    return await _blob_is_referenced(
        session,
        storage_backend=photo.storage_backend,
        storage_key=photo.storage_key,
        storage_config_id=photo.storage_config_id,
        other_than=photo.id,
    )


async def delete_unreferenced_blobs(session: AsyncSession, blobs: Iterable[BlobRef]) -> None:
    """Best-effort delete of :data:`BlobRef` blobs no committed row references.

    Called after committed bulk photo deletes (such as branch merge). Re-checks
    committed rows first so shared blobs survive; logs errors and never raises
    (concurrent ``delete_photo`` or branch copies can still race).
    """
    released = sorted(set(blobs), key=lambda ref: (ref[0], ref[1], str(ref[2] or "")))
    if not released:
        return
    for storage_backend, storage_key, storage_config_id in released:
        # Delete from the exact backend and storage version the blob was written
        # to: the same key in another backend or config names a different object.
        try:
            storage = await driver_for_blob(session, storage_backend, storage_config_id)
        except Exception:
            logger.exception(
                "Cannot reach the %s backend; released photo blob %s left behind",
                storage_backend,
                storage_key,
            )
            continue
        try:
            referenced = await _blob_is_referenced(
                session,
                storage_backend=storage_backend,
                storage_key=storage_key,
                storage_config_id=storage_config_id,
            )
        except Exception:
            # A failed read leaves the transaction unusable for the rest of the
            # list, so stop rather than log the same failure once per key.
            logger.exception(
                "Could not check %d released photo blob(s) for other references",
                len(released),
            )
            return
        if referenced:
            continue
        try:
            await storage.delete(storage_key)
        except Exception:
            logger.exception("Failed to delete released photo blob %s", storage_key)


async def delete_photo(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    photo_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
) -> None:
    event = await _get_plan_writable_event(session, slug, event_id, actor_id)
    photo = await _photo_on(session, event, photo_id)
    # Figma rows have no blob. Delete an uploaded blob only when no other row
    # references it (branch copies share one blob), and delete it before the DB
    # row so a storage error leaves the row retryable. Event, branch, and
    # project FK cascades do not touch storage.
    if (
        photo.kind == PHOTO_KIND_PHOTO
        and photo.storage_key
        and not await _blob_referenced_elsewhere(session, photo)
    ):
        # Through the backend the ROW names: after a backend switch the current
        # driver would look this key up in the wrong store.
        storage = await _storage_of(session, photo)
        if storage is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This photo is stored on the '{photo.storage_backend}' backend, which "
                    "this instance cannot reach, so its file cannot be deleted with it."
                ),
            )
        await storage.delete(photo.storage_key)
    await session.delete(photo)
    await session.commit()


def _unsafe_url_char(char: str) -> bool:
    """Whitespace, a control or format character, or ASCII RFC 3986 never allows raw.

    Non-ASCII letters pass: chat clients often show a file-name slug decoded, and
    the host is pinned to ASCII by the host check anyway.
    """
    if ord(char) < 128:
        return not 33 <= ord(char) <= 126 or char in _URL_UNSAFE_CHARS
    return char.isspace() or not char.isprintable()


def is_figma_url(url: str) -> bool:
    """Return whether ``url`` is a valid HTTPS Figma share link.

    Requires ``https`` on ``figma.com`` or ``www.figma.com`` (no credentials or
    port) and a ``/{file,proto,design,board}/{key}`` or ``/community/file/{key}``
    path, allowing any query or fragment.
    """
    if any(_unsafe_url_char(char) for char in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        # An unbalanced ``[`` in the host, or a host that normalises to a delimiter.
        return False
    if parts.scheme != "https" or parts.netloc.lower() not in _FIGMA_HOSTS:
        return False
    segments = parts.path.split("/")[1:]
    if segments[:2] == ["community", "file"]:
        segments = segments[1:]
    return (
        len(segments) >= 2
        and segments[0].lower() in _FIGMA_FILE_KINDS
        and _FIGMA_KEY.fullmatch(segments[1]) is not None
    )


async def attach_figma(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    *,
    external_url: str,
    title: str,
    uploaded_by_user_id: uuid.UUID | None,
) -> EventPhoto:
    normalized_url = external_url.strip()
    if not is_figma_url(normalized_url):
        raise HTTPException(
            status_code=422,
            detail="Only Figma URLs (figma.com/file, /design, /proto, /board) are supported",
        )

    event = await _get_plan_writable_event(session, slug, event_id, uploaded_by_user_id)
    await _ensure_attachment_room(session, event)
    next_order = await session.scalar(
        select(func.coalesce(func.max(EventPhoto.sort_order), -1) + 1).where(
            EventPhoto.event_id == event.id
        )
    )

    photo = EventPhoto(
        project_id=event.project_id,
        event_id=event.id,
        uploaded_by_user_id=uploaded_by_user_id,
        kind=PHOTO_KIND_FIGMA,
        external_url=normalized_url,
        original_filename=(title or "Figma frame")[:500],
        content_type="application/x-figma-embed",
        size_bytes=0,
        storage_backend=None,
        storage_key=None,
        sort_order=int(next_order or 0),
    )
    session.add(photo)
    await session.commit()
    await session.refresh(photo)
    return photo


async def list_comments(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    photo_id: uuid.UUID,
) -> list[EventPhotoComment]:
    # Validates that the photo belongs to this event/project before returning
    # comments — keeps cross-project leakage from being possible via id-guess.
    await get_photo(session, slug, event_id, photo_id)
    rows = await session.execute(
        select(EventPhotoComment)
        .where(EventPhotoComment.photo_id == photo_id)
        .order_by(EventPhotoComment.created_at.asc())
    )
    return list(rows.scalars().all())


async def create_comment(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    photo_id: uuid.UUID,
    *,
    body: str,
    parent_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
) -> EventPhotoComment:
    event = await _get_event(session, slug, event_id)
    await _photo_on(session, event, photo_id)
    held = await session.scalar(
        select(func.count())
        .select_from(EventPhotoComment)
        .where(EventPhotoComment.photo_id == photo_id)
    )
    if int(held or 0) >= MAX_COMMENTS_PER_PHOTO:
        raise HTTPException(
            status_code=409,
            detail=f"An attachment's thread holds at most {MAX_COMMENTS_PER_PHOTO} comments",
        )
    if parent_id is not None:
        parent = await session.get(EventPhotoComment, parent_id)
        if parent is None or parent.photo_id != photo_id:
            raise HTTPException(status_code=400, detail="parent_id must belong to this photo")

    comment = EventPhotoComment(
        photo_id=photo_id,
        parent_id=parent_id,
        user_id=user_id,
        body=body.strip(),
    )
    session.add(comment)
    await session.flush()
    # Best-effort, in a savepoint: a failed mention never fails the comment.
    await notification_announce.best_effort(
        session,
        "photo comment mentions",
        lambda: _announce_photo_comment_mentions(session, slug, event, comment),
    )
    await session.commit()
    await session.refresh(comment)
    return comment


async def _announce_photo_comment_mentions(
    session: AsyncSession, slug: str, event: Event, comment: EventPhotoComment
) -> None:
    """Notify @mentions in a screenshot thread.

    Screenshot threads have no watchers of their own. Targets the event's
    canonical discussion home (the main twin of a branch copy).
    """
    if not mentioned_user_ids(comment.body):
        return
    home_id = await subscription_service.canonical_event_id(session, event.project_id, event)
    who = await notification_announce.actor_label(session, comment.user_id)
    label = event.name or "an event"
    await notification_announce.announce_mentions(
        session,
        body=comment.body,
        title=f"{who} mentioned you on a screenshot of {label}",
        common={
            "project_id": event.project_id,
            "entity_type": subscription_service.EVENT,
            "entity_id": home_id,
            "url": await project_link(session, event.project_id, f"/events/detail/{home_id}"),
            "body": excerpt(comment.body),
            "actor_user_id": comment.user_id,
        },
    )


async def ensure_comment_deletable(
    session: AsyncSession, comment: EventPhotoComment, user: User, project_id: uuid.UUID
) -> None:
    """Raise 403 unless ``user`` is the comment's author or a project owner.

    Project ``owner`` means an org owner or admin (``project_access.member_role``);
    route editor checks alone do not allow deleting another user's comment.
    Comments with ``user_id=None`` require an owner. Shared by event and photo threads.
    """
    if comment.user_id is not None and comment.user_id == user.id:
        return
    if await project_access.member_role(session, user, project_id) == project_access.OWNER:
        return
    raise HTTPException(
        status_code=403,
        detail="Only the comment's author or an owner can delete it",
    )


async def delete_comment(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    photo_id: uuid.UUID,
    comment_id: uuid.UUID,
    *,
    user: User,
) -> None:
    event = await _get_event(session, slug, event_id)
    await _photo_on(session, event, photo_id)
    comment = await session.get(EventPhotoComment, comment_id)
    if comment is None or comment.photo_id != photo_id:
        raise HTTPException(status_code=404, detail="Comment not found")
    await ensure_comment_deletable(session, comment, user, event.project_id)
    await session.delete(comment)
    await session.commit()


async def reorder_photos(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    photo_ids: list[uuid.UUID],
    *,
    actor_id: uuid.UUID,
) -> list[EventPhoto]:
    # Reject duplicates before the set check below, or a repeated id overwrites
    # its sort_order and appears twice in the response.
    if len(set(photo_ids)) != len(photo_ids):
        raise HTTPException(
            status_code=422,
            detail="photo_ids repeats a photo; list every photo on this event exactly once",
        )
    event = await _get_plan_writable_event(session, slug, event_id, actor_id)

    rows = await session.execute(select(EventPhoto).where(EventPhoto.event_id == event.id))
    photos = list(rows.scalars().all())
    by_id = {photo.id: photo for photo in photos}
    if set(by_id.keys()) != set(photo_ids):
        raise HTTPException(
            status_code=400,
            detail="photo_ids must list every photo on this event exactly once",
        )

    for index, pid in enumerate(photo_ids):
        by_id[pid].sort_order = index

    await session.commit()
    return [by_id[pid] for pid in photo_ids]


# (backend, error type) pairs ``url_for`` has already logged a traceback for.
_PUBLIC_URL_FAILURES_LOGGED: set[tuple[str, str]] = set()


def _log_public_url_failure(backend_name: str, exc: Exception) -> None:
    marker = (backend_name, type(exc).__qualname__)
    if marker in _PUBLIC_URL_FAILURES_LOGGED:
        logger.debug("Direct photo URL unavailable on the %s backend: %r", backend_name, exc)
        return
    _PUBLIC_URL_FAILURES_LOGGED.add(marker)
    logger.warning(
        "Cannot build a direct photo URL on the %s backend; serving photos through the API",
        backend_name,
        exc_info=exc,
    )


async def _storage_of(session: AsyncSession | None, photo: EventPhoto) -> PhotoStorage | None:
    """Return the storage driver for ``photo``'s own backend and config, or ``None``.

    ``None`` for Figma rows, and for rows with a ``storage_config_id`` when there
    is no ``session`` to load it. Also ``None`` when the driver cannot be built:
    ``url_for`` then falls back to ``/file`` and ``read_blob`` answers 409.
    """
    if photo.kind != PHOTO_KIND_PHOTO or not photo.storage_backend:
        return None
    if photo.storage_config_id is not None and session is None:
        return None
    try:
        if session is None:
            return storage_for(photo.storage_backend)
        return await driver_for_blob(session, photo.storage_backend, photo.storage_config_id)
    except Exception:
        logger.warning(
            "Photo %s names storage backend %r, which this instance cannot reach",
            photo.id,
            photo.storage_backend,
            exc_info=True,
        )
        return None


def content_disposition(photo: EventPhoto) -> str:
    """``inline`` with a filename no header or path can be smuggled through.

    The quoted ``filename`` keeps letters, digits, ``.``, ``_`` and ``-`` of the
    uploaded name; the RFC 5987 ``filename*`` carries the original, encoded.
    """
    original = (photo.original_filename or "")[:200]
    fallback = _UNSAFE_FILENAME_CHARS.sub("_", original).strip("._")
    if not fallback:
        fallback = f"{photo.id}{_EXT_BY_MIME.get(photo.content_type or '', '')}"
    value = f'inline; filename="{fallback}"'
    if original and original != fallback:
        value += f"; filename*=UTF-8''{quote(original, safe='')}"
    return value


async def read_blob(session: AsyncSession, photo: EventPhoto) -> bytes:
    """Read ``photo``'s bytes from the backend recorded on the row, or raise 409.

    Uses the row's own ``storage_backend`` rather than the active upload driver
    so blobs written before a backend switch remain readable.
    """
    storage = await _storage_of(session, photo)
    if storage is None or not photo.storage_key:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This photo is stored on the '{photo.storage_backend}' backend, which this "
                "instance cannot read. Restore that backend's configuration, or migrate the "
                "objects before switching."
            ),
        )
    return await storage.read(photo.storage_key)


async def url_for(
    photo: EventPhoto,
    slug: str,
    org_slug: str | None = None,
    *,
    session: AsyncSession | None = None,
) -> str:
    """Build the client URL for ``photo``: Figma embed, direct URL, or ``/file``.

    ``/file`` is used for local storage, an unreachable backend, or credentials
    that cannot sign. Pass the ``org_slug`` in which ``slug`` was resolved: slugs
    are unique only per organization, so the URL without it may hit another one.
    """
    if photo.kind == PHOTO_KIND_FIGMA:
        return photo.external_url or ""

    # The row's OWN backend, not the one new uploads go to: an instance switched
    # from local to GCS (or back) still holds rows from the other store, and the
    # key only means anything there. A row naming a backend
    # this build has no driver for keeps the /file URL, which says so properly.
    storage = await _storage_of(session, photo)
    if photo.storage_key and storage is not None:
        try:
            external = await storage.public_url(photo.storage_key, photo.content_type)
        except Exception as exc:  # noqa: BLE001
            # Fall back to ``/file`` when signing raises (such as ADC or
            # workload identity credentials that can read blobs but cannot sign).
            # Log once per backend and exception type so listings do not spam logs.
            _log_public_url_failure(storage.backend_name, exc)
        else:
            if external:
                return external

    path = f"/projects/{slug}/events/{photo.event_id}/photos/{photo.id}/file"
    if org_slug:
        return f"/api/v1/orgs/{org_slug}{path}"
    return f"/api/v1{path}"
