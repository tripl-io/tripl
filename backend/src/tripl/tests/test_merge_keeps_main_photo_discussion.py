"""Taking main's side of a photo or its event keeps main's comments on it."""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from tripl.models.event import Event
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.event_type import EventType
from tripl.services.plan.plan_branch_merge_photos import with_discussion_of
from tripl.services.plan.plan_branch_three_way_model import PRESENCE_FIELD
from tripl.services.plan.plan_branch_three_way_slots import build_slots
from tripl.tests._branch_conflicts import _sides
from tripl.tests._branch_update import EVENT, _conflict_hashes, _edit, _ids, _one, _seed, _url
from tripl.tests.conftest import TestSessionLocal

Snapshot = dict[str, Any]
URL = "https://figma.example/one"


def _photo(slot: int, *comments: str, url: str = URL) -> Snapshot:
    return {
        "kind": "figma",
        "external_url": url,
        "sort_order": slot,
        "comments": [
            {"user_fingerprint": None, "body_fingerprint": body, "replies": []} for body in comments
        ],
    }


def _drop_event(branch: Snapshot) -> None:
    branch["events"] = []


def _drop_type(branch: Snapshot) -> None:
    branch["events"], branch["relations"] = [], []
    del branch["event_types"][0]


def _keep_photos(*slots: int) -> Callable[[Snapshot], None]:
    def edit(branch: Snapshot) -> None:
        event = branch["events"][0]
        event["photos"] = [photo for photo in event["photos"] if photo["sort_order"] in slots]

    return edit


def _drop_comments(branch: Snapshot) -> None:
    branch["events"][0]["photos"][0]["comments"] = []


@pytest.mark.parametrize("origins_complete", [True, False])
@pytest.mark.parametrize(
    ("photos", "edit", "threads"),
    [
        ([_photo(0, "a")], _drop_event, [[]]),
        ([_photo(0, "a")], _drop_type, [[]]),
        ([_photo(0, "a")], _keep_photos(), [[]]),
        ([_photo(0, "a"), _photo(1, "b", url="other")], _keep_photos(1), [[], ["b"]]),
        ([_photo(0, "a"), _photo(1, "b")], _keep_photos(1), [[], []]),
        ([_photo(0, "a"), _photo(1, "b")], _keep_photos(0, 1), [["a"], ["b"]]),
        # Deleted by the branch itself, off a photo it still has.
        ([_photo(0, "a")], _drop_comments, [["a"]]),
    ],
    ids=["event", "type", "photo", "other-photo", "one-copy", "nothing", "comment"],
)
def test_the_new_base_has_a_thread_only_for_photos_the_branch_held(
    photos: list[Snapshot],
    edit: Callable[[Snapshot], None],
    threads: list[list[str]],
    origins_complete: bool,
) -> None:
    base, main, branch = _sides()
    for side in (base, main, branch):
        side["events"][0]["photos"] = copy.deepcopy(photos)
    main["events"][0]["photos"][0]["comments"] += _photo(0, "since the cut")["comments"]
    if not origins_complete:
        del branch["events"][0]["origin_id"]
    edit(branch)
    slots = build_slots("event", base, main, branch, origins_complete=origins_complete, blockers=[])

    [event] = with_discussion_of(main, slots)["events"]

    found = sorted(event["photos"], key=lambda photo: photo["sort_order"])
    assert [[c["body_fingerprint"] for c in photo["comments"]] for photo in found] == threads


async def _add_photo(session: Any, event: Event, slot: int, url: str, comment: str | None) -> None:
    photo_id = uuid.uuid4()
    session.add(
        EventPhoto(
            id=photo_id,
            project_id=event.project_id,
            event_id=event.id,
            kind="figma",
            external_url=url,
            sort_order=slot,
        )
    )
    await session.flush()
    if comment is not None:
        session.add(EventPhotoComment(photo_id=photo_id, body=comment))


async def _drop_photo(branch_id: str, slot: int) -> None:
    event = await _one(Event, branch_id, name=EVENT)
    async with TestSessionLocal() as session:
        photo_id = await session.scalar(
            select(EventPhoto.id).where(
                EventPhoto.event_id == event.id, EventPhoto.sort_order == slot
            )
        )
        await session.execute(
            delete(EventPhotoComment).where(EventPhotoComment.photo_id == photo_id)
        )
        await session.execute(delete(EventPhoto).where(EventPhoto.id == photo_id))
        await session.commit()


@pytest.mark.parametrize("by_update", [False, True])
@pytest.mark.parametrize("dropped", ["event", "event_type", "photo", "one_copy"])
async def test_taking_mains_side_keeps_its_comments_from_before_the_cut(
    client: AsyncClient, dropped: str, by_update: bool
) -> None:
    slug = f"photo-thread-{dropped}-{int(by_update)}".replace("_", "-")
    comments = {"first", "second"}

    async def with_photos(session: Any, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        event = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        second_url = URL if dropped == "one_copy" else "https://figma.example/two"
        await _add_photo(session, event, 0, URL, "first")
        await _add_photo(session, event, 1, second_url, "second")

    branch_id = await _seed(client, slug, with_photos)
    _project_id, main_id = await _ids(slug)
    pick = {"entity_type": "event", "entity_name": f"track.{EVENT}", "choice": "ours"}
    if dropped in ("event", "event_type"):
        await _edit(Event, main_id, {"name": EVENT}, description="main")
        model, path, name = (
            (Event, "events", EVENT) if dropped == "event" else (EventType, "event-types", "track")
        )
        row = await _one(model, branch_id, name=name)
        gone = await client.delete(
            f"/api/v1/projects/{slug}/{path}/{row.id}", params={"branch": branch_id}
        )
        assert gone.status_code == 204, gone.text
        pick["field_name"] = PRESENCE_FIELD
        if dropped == "event_type":
            pick.update(entity_type="event_type", entity_name="track")
    else:
        await _drop_photo(branch_id, 0)
        main_event = await _one(Event, main_id, name=EVENT)
        async with TestSessionLocal() as session:
            await _add_photo(session, main_event, 2, "https://figma.example/three", None)
            await session.commit()
        pick["field_name"] = "photos"

    hashes = await _conflict_hashes(client, slug, branch_id)
    pick["main_value_hash"] = hashes[(pick["entity_type"], pick["entity_name"], pick["field_name"])]
    if by_update:
        updated = await client.post(_url(slug, branch_id), json={"resolutions": [pick]})
        assert updated.status_code == 200, updated.text
    for action in ("submit", "approve"):
        moved = await client.post(_url(slug, branch_id, "transition"), json={"action": action})
        assert moved.status_code == 200, moved.text
    if not by_update:
        saved = await client.post(_url(slug, branch_id, "resolutions"), json=pick)
        assert saved.status_code == 201, saved.text
    merged = await client.post(_url(slug, branch_id, "merge"))

    assert merged.status_code == 200, merged.text
    async with TestSessionLocal() as session:
        bodies = await session.scalars(
            select(EventPhotoComment.body)
            .join(EventPhoto, EventPhoto.id == EventPhotoComment.photo_id)
            .join(Event, Event.id == EventPhoto.event_id)
            .where(Event.branch_id == main_id)
        )
        assert set(bodies) == comments
