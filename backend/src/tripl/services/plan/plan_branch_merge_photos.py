"""Three-way merge for event photo attachments and their comment threads.

Attachments are matched by content identity without copying blobs; ``storage_key``
and ``external_url`` are reused. Deleted main rows are bulk-deleted without
touching storage inside the transaction so a rollback cannot leave rows pointing
at missing blobs. Their blob refs are returned in ``released_blobs`` for
post-commit cleanup if no remaining row references them. Does not commit.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.services.events.event_photo_service import PHOTO_KIND_PHOTO, BlobRef
from tripl.services.plan.plan_branch_three_way_model import Slot
from tripl.services.plan.plan_revision_service import _snapshot_fingerprint


def _plain(value: object) -> object:
    """An enum column's value as the snapshot stores it (a plain string)."""
    return None if value is None else str(value)


def _photo_identity(photo: EventPhoto) -> tuple[object, ...]:
    """Stable content identity for matching an attachment across branches and snapshots.

    Excludes ``id``, ``created_at`` and ``sort_order`` so canvas reorders update
    in place rather than deleting and recreating rows. Fingerprints
    ``storage_key`` the same way plan snapshots do.
    """
    return (
        _plain(photo.kind),
        photo.original_filename,
        photo.content_type,
        photo.size_bytes,
        photo.external_url,
        _plain(photo.storage_backend),
        _snapshot_fingerprint(photo.storage_key),
    )


def _snapshot_photo_identity(photo: dict[str, Any]) -> tuple[object, ...]:
    """``_photo_identity`` for a photo entry of a plan snapshot."""
    return (
        photo.get("kind"),
        photo.get("original_filename"),
        photo.get("content_type"),
        photo.get("size_bytes"),
        photo.get("external_url"),
        photo.get("storage_backend"),
        photo.get("storage_key_fingerprint"),
    )


def with_discussion_of(main: dict[str, Any], slots: Sequence[Slot]) -> dict[str, Any]:
    """Return ``main`` as a new branch base with each photo's comments taken from the old base.

    Updates do not copy main's comments onto the branch, so main-only comments in
    the base would read as branch deletions. A photo the branch removed gets none.
    If it removed any copy of a repeated attachment, no copy keeps comments,
    because nothing says whose thread is left.
    """
    slot_of = {slot.main["id"]: slot for slot in slots if slot.main is not None}

    def photos(event: dict[str, Any]) -> list[dict[str, Any]]:
        slot = slot_of.get(event["id"])
        old = slot.base if slot is not None else None
        branch = slot.branch if slot is not None else None
        held = Counter(map(_snapshot_photo_identity, (branch or {}).get("photos") or []))
        known: dict[tuple[object, ...], list[dict[str, Any]]] = {}
        for photo in (old or {}).get("photos") or []:
            known.setdefault(_snapshot_photo_identity(photo), []).append(photo)
        known = {key: rows for key, rows in known.items() if held[key] >= len(rows)}

        def rebased(photo: dict[str, Any]) -> dict[str, Any]:
            rows = known.get(_snapshot_photo_identity(photo), [])
            same_slot = [row for row in rows if row.get("sort_order") == photo.get("sort_order")]
            twin = next(iter(same_slot or rows), None)
            if twin is None:
                return {**photo, "comments": []}
            rows.remove(twin)
            return {**photo, "comments": twin.get("comments") or []}

        return sorted(
            map(rebased, event.get("photos") or []),
            key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
        )

    return {
        **main,
        "events": [{**event, "photos": photos(event)} for event in main.get("events", [])],
    }


def _three_way_count(*, base: int, ours: int, theirs: int) -> int:
    """Three-way merged copy count for one attachment identity.

    An unchanged side defers to the other. Equal moves count once; divergent
    moves apply the branch delta on top of main's count, clamped at zero.
    """
    if theirs == base:
        return ours
    if ours in (base, theirs):
        return theirs
    return max(0, ours + theirs - base)


def _split_identity_rows[M, B](
    main_rows: Sequence[M], branch_rows: Sequence[B], keep: int
) -> tuple[list[tuple[M, B]], list[B], list[M]]:
    """Partition main and branch rows of one attachment into ``(pairs, added, doomed)``.

    Leaves main with ``keep`` rows total. Reserves branch additions first so
    concurrent additions on both sides are not consumed as pairs.
    """
    kept_main = list(main_rows[:keep])
    doomed = list(main_rows[keep:])
    n_added = min(max(0, keep - len(kept_main)), len(branch_rows))
    n_paired = min(len(kept_main), len(branch_rows) - n_added)
    pairs = list(zip(kept_main[:n_paired], branch_rows[:n_paired], strict=True))
    return pairs, list(branch_rows[n_paired : n_paired + n_added]), doomed


def _base_thread_for(
    branch_photo: EventPhoto, base_rows: Sequence[dict[str, Any]]
) -> tuple[set[tuple[object, ...]], bool]:
    """Return ``(base_comment_keys, deletions_allowed)`` for one branch photo.

    A single base copy is the photo's own. Among several, the only one with the
    same ``sort_order`` is. If none can be singled out, all copies' keys are joined
    and deletions are not allowed: a missing comment may be another copy's.
    """
    same_slot = [p for p in base_rows if p.get("sort_order") == branch_photo.sort_order]
    attributed = same_slot if len(same_slot) == 1 else list(base_rows)
    keys: set[tuple[object, ...]] = set()
    for base_photo in attributed:
        keys |= _snapshot_comment_keys(base_photo.get("comments") or [])
    return keys, len(attributed) == 1


def _snapshot_comment_keys(threads: Sequence[Any]) -> set[tuple[object, ...]]:
    """The ``_comment_thread_in_order`` keys of a snapshot photo's comments."""
    keys: set[tuple[object, ...]] = set()

    def walk(nodes: Sequence[Any], parent_key: tuple[object, ...]) -> None:
        seen: dict[tuple[object, ...], int] = {}
        for node in nodes:
            if not isinstance(node, dict):
                continue
            body_key = (parent_key, node.get("user_fingerprint"), node.get("body_fingerprint"))
            occurrence = seen.get(body_key, 0)
            seen[body_key] = occurrence + 1
            key = (*body_key, occurrence)
            keys.add(key)
            walk(node.get("replies") or [], key)

    walk(threads, ())
    return keys


def _comment_thread_in_order(
    rows: Sequence[EventPhotoComment],
) -> list[tuple[EventPhotoComment, tuple[object, ...]]]:
    """Return comments parent-first, each paired with its snapshot content key.

    Keys include parent key, fingerprinted author and body, and sibling
    occurrence index so duplicate texts stay distinct. Parent-first order
    satisfies the self-FK when inserting replies.
    """
    by_parent: dict[uuid.UUID | None, list[EventPhotoComment]] = {}
    known = {row.id for row in rows}
    for row in rows:
        # A parent outside this photo's thread cannot be reached by the walk, so
        # treat its child as top-level rather than dropping it silently.
        parent_id = row.parent_id if row.parent_id in known else None
        by_parent.setdefault(parent_id, []).append(row)

    ordered: list[tuple[EventPhotoComment, tuple[object, ...]]] = []
    canonical_by_id: dict[uuid.UUID, str] = {}

    def canonical(row: EventPhotoComment) -> str:
        # The row's subtree in the snapshot's own shape and order. Numbering
        # identical siblings in THIS order (not created_at: a branch copy's
        # rows share one) gives each the occurrence the merge base gave it, so
        # a reply cannot swap parents between the two and read as deleted.
        if row.id not in canonical_by_id:
            node = {
                "user_fingerprint": _snapshot_fingerprint(row.user_id),
                "body_fingerprint": _snapshot_fingerprint(row.body),
                "replies": [
                    json.loads(canonical(child))
                    for child in sorted(by_parent.get(row.id, []), key=canonical)
                ],
            }
            canonical_by_id[row.id] = json.dumps(node, sort_keys=True, separators=(",", ":"))
        return canonical_by_id[row.id]

    def walk(parent_id: uuid.UUID | None, parent_key: tuple[object, ...]) -> None:
        seen: dict[tuple[object, ...], int] = {}
        siblings = sorted(
            by_parent.get(parent_id, []),
            key=lambda item: (canonical(item), item.created_at, item.id),
        )
        for row in siblings:
            body_key = (
                parent_key,
                _snapshot_fingerprint(row.user_id),
                _snapshot_fingerprint(row.body),
            )
            occurrence = seen.get(body_key, 0)
            seen[body_key] = occurrence + 1
            key = (*body_key, occurrence)
            ordered.append((row, key))
            walk(row.id, key)

    walk(None, ())
    return ordered


def _comments_deleted_on_branch(
    target_thread: list[tuple[EventPhotoComment, tuple[object, ...]]],
    *,
    base_keys: set[tuple[object, ...]],
    source_keys: set[tuple[object, ...]],
) -> list[uuid.UUID]:
    """Target comments the branch deleted: in the base, gone from the branch.

    A comment main has since answered is kept — deleting it would cascade the
    reply main wrote after the cut, which the branch never saw.
    """
    key_by_id = {row.id: key for row, key in target_thread}
    children: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row, _key in target_thread:
        if row.parent_id is not None and row.parent_id in key_by_id:
            children.setdefault(row.parent_id, []).append(row.id)

    def answered_on_main(row_id: uuid.UUID) -> bool:
        return any(
            key_by_id[child] not in base_keys or answered_on_main(child)
            for child in children.get(row_id, [])
        )

    return [
        row.id
        for row, key in target_thread
        if key in base_keys and key not in source_keys and not answered_on_main(row.id)
    ]


async def _merge_photo_comments(
    session: AsyncSession,
    *,
    target_photo_id: uuid.UUID,
    source_photo_id: uuid.UUID,
    base_thread: tuple[set[tuple[object, ...]], bool],
) -> None:
    """Merge ``source_photo_id`` comments into ``target_photo_id`` three-way against base.

    Adds new branch comments, keeps main deletions (dropping branch replies
    under them), and applies branch deletions only when ``base_thread[1]`` is
    true so ambiguous duplicate photos never delete comments by mistake.
    """
    base_keys, deletions_allowed = base_thread
    target_rows = list(
        (
            await session.execute(
                select(EventPhotoComment).where(EventPhotoComment.photo_id == target_photo_id)
            )
        )
        .scalars()
        .all()
    )
    source_rows = list(
        (
            await session.execute(
                select(EventPhotoComment).where(EventPhotoComment.photo_id == source_photo_id)
            )
        )
        .scalars()
        .all()
    )
    target_thread = _comment_thread_in_order(target_rows)
    source_thread = _comment_thread_in_order(source_rows)
    source_key_by_id = {row.id: key for row, key in source_thread}
    doomed_ids = (
        _comments_deleted_on_branch(
            target_thread, base_keys=base_keys, source_keys=set(source_key_by_id.values())
        )
        if deletions_allowed
        else []
    )
    if doomed_ids:
        await session.execute(delete(EventPhotoComment).where(EventPhotoComment.id.in_(doomed_ids)))
    doomed = set(doomed_ids)
    target_id_by_key = {key: row.id for row, key in target_thread if row.id not in doomed}
    inserted_id_by_source_id: dict[uuid.UUID, uuid.UUID] = {}
    deleted_on_main: set[uuid.UUID] = set()
    for row, key in source_thread:
        if key in target_id_by_key:
            continue
        # On main at the cut and deleted there since: main's deletion took the
        # replies with it, so a reply the branch wrote under it goes too rather
        # than surfacing on main as a top-level comment answering nothing.
        if key in base_keys or row.parent_id in deleted_on_main:
            deleted_on_main.add(row.id)
            continue
        parent_id: uuid.UUID | None = None
        if row.parent_id is not None:
            # The parent is either a comment this call just carried over, or one
            # the target already had under the same key.
            parent_key = source_key_by_id.get(row.parent_id)
            parent_id = inserted_id_by_source_id.get(row.parent_id) or (
                target_id_by_key.get(parent_key) if parent_key is not None else None
            )
        new_id = uuid.uuid4()
        inserted_id_by_source_id[row.id] = new_id
        session.add(
            EventPhotoComment(
                id=new_id,
                photo_id=target_photo_id,
                parent_id=parent_id,
                user_id=row.user_id,
                body=row.body,
                # When it was written, not when it was merged: the thread on
                # main is ordered by created_at.
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
        # A later reply keyed under this comment must find it.
        target_id_by_key[key] = new_id
    await session.flush()


async def merge_photos(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    main_event_id: uuid.UUID,
    branch_event_id: uuid.UUID,
    base_event: dict[str, Any] | None,
) -> set[BlobRef]:
    """Merge the branch event's canvas into main's; the uploads main's lost rows pointed at."""
    branch_photos = list(
        (
            await session.execute(
                select(EventPhoto)
                .where(EventPhoto.event_id == branch_event_id)
                .order_by(EventPhoto.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    main_photos = list(
        (
            await session.execute(
                select(EventPhoto)
                .where(EventPhoto.event_id == main_event_id)
                .order_by(EventPhoto.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    # Paired by what each attachment IS and decided one by one: a branch that
    # only talked about a photo gets here too, and must leave main's own
    # additions, deletions and moves as they are.
    released_blobs: set[BlobRef] = set()
    base_photos_by_identity: dict[tuple[object, ...], list[dict[str, Any]]] = {}
    for base_photo in (base_event or {}).get("photos") or []:
        if isinstance(base_photo, dict):
            base_photos_by_identity.setdefault(_snapshot_photo_identity(base_photo), []).append(
                base_photo
            )
    branch_by_identity: dict[tuple[object, ...], list[EventPhoto]] = {}
    for bp in branch_photos:
        branch_by_identity.setdefault(_photo_identity(bp), []).append(bp)
    main_by_identity: dict[tuple[object, ...], list[EventPhoto]] = {}
    for m_ph in main_photos:
        main_by_identity.setdefault(_photo_identity(m_ph), []).append(m_ph)

    kept_pairs: list[tuple[EventPhoto, EventPhoto]] = []
    added_pairs: list[tuple[uuid.UUID, EventPhoto]] = []
    doomed_photo_ids: list[uuid.UUID] = []
    base_thread_by_source_id: dict[uuid.UUID, tuple[set[tuple[object, ...]], bool]] = {}
    for identity in {**branch_by_identity, **main_by_identity}:
        b_rows = branch_by_identity.get(identity, [])
        m_rows = main_by_identity.get(identity, [])
        base_rows = base_photos_by_identity.get(identity, [])
        keep = _three_way_count(base=len(base_rows), ours=len(m_rows), theirs=len(b_rows))
        pairs, added, doomed_rows = _split_identity_rows(m_rows, b_rows, keep)
        doomed_photo_ids.extend(m_ph.id for m_ph in doomed_rows)
        for m_ph in doomed_rows:
            if m_ph.kind == PHOTO_KIND_PHOTO and m_ph.storage_backend and m_ph.storage_key:
                released_blobs.add(
                    (str(m_ph.storage_backend), m_ph.storage_key, m_ph.storage_config_id)
                )
        base_sort_orders = {base_photo.get("sort_order") for base_photo in base_rows}
        for main_photo, bp in pairs:
            # Position is left out of the identity so that re-ordering a
            # canvas does not read as "different attachment"; it is
            # carried over only when the branch is the side that moved it.
            if bp.sort_order not in base_sort_orders:
                main_photo.sort_order = bp.sort_order
        kept_pairs.extend(pairs)
        added_pairs.extend((uuid.uuid4(), bp) for bp in added)
        for bp in b_rows:
            base_thread_by_source_id[bp.id] = _base_thread_for(bp, base_rows)

    if doomed_photo_ids:
        await session.execute(delete(EventPhoto).where(EventPhoto.id.in_(doomed_photo_ids)))
        await session.flush()

    for new_ph_id, bp in added_pairs:
        session.add(
            EventPhoto(
                id=new_ph_id,
                project_id=project_id,
                event_id=main_event_id,
                uploaded_by_user_id=bp.uploaded_by_user_id,
                original_filename=bp.original_filename,
                content_type=bp.content_type,
                size_bytes=bp.size_bytes,
                kind=bp.kind,
                external_url=bp.external_url,
                storage_backend=bp.storage_backend,
                storage_key=bp.storage_key,
                storage_org_id=bp.storage_org_id,
                storage_config_id=bp.storage_config_id,
                sort_order=bp.sort_order,
            )
        )
    await session.flush()

    for target_photo_id, source_photo in [
        *((main_photo.id, bp) for main_photo, bp in kept_pairs),
        *((new_ph_id, bp) for new_ph_id, bp in added_pairs),
    ]:
        await _merge_photo_comments(
            session,
            target_photo_id=target_photo_id,
            source_photo_id=source_photo.id,
            base_thread=base_thread_by_source_id.get(source_photo.id, (set(), False)),
        )
    await session.flush()
    return released_blobs
