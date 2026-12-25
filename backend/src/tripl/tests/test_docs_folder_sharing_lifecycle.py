"""A folder's sharing rule ends with its last note, and reading a hidden one is audited."""

import pytest
from httpx import AsyncClient

from tripl.tests._docs_sharing_helpers import (
    BASE,
    Crew,
    audit_rows,
    crew,  # noqa: F401
    put,
    share,
)


async def _delete_file(who: AsyncClient) -> None:
    resp = await who.delete(f"{BASE}/file", params={"scope": "project", "path": "a/b/x.md"})
    assert resp.status_code == 204, resp.text


async def _delete_folder(who: AsyncClient) -> None:
    resp = await who.delete(f"{BASE}/folder", params={"scope": "project", "path": "a/b/"})
    assert resp.status_code == 200, resp.text


async def _move(who: AsyncClient, source: str, target: str, *, folder: bool) -> None:
    resp = await who.post(
        f"{BASE}/move",
        json={"scope": "project", "from_path": source, "to_path": target, "folder": folder},
    )
    assert resp.status_code == 200, resp.text


async def _move_file(who: AsyncClient) -> None:
    await _move(who, "a/b/x.md", "elsewhere/x.md", folder=False)


async def _move_folder(who: AsyncClient) -> None:
    await _move(who, "a/b/", "elsewhere/", folder=True)


async def _mirror(who: AsyncClient) -> None:
    resp = await who.post(
        f"{BASE}/import",
        params={"scope": "project", "mode": "mirror"},
        json={"files": [{"path": "other.md", "content": "o"}]},
    )
    assert resp.status_code == 200, resp.text


async def _sharing(who: AsyncClient, path: str) -> dict[str, object]:
    resp = await who.get(f"{BASE}/folder/sharing", params={"scope": "project", "path": path})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.parametrize(
    "remove", [_delete_file, _delete_folder, _move_file, _move_folder, _mirror]
)
@pytest.mark.parametrize("ruled", ["a/", "a/b/"])
async def test_folder_rule_ends_with_its_last_note(
    crew: Crew,  # noqa: F811
    remove,
    ruled: str,
) -> None:
    await put(crew.owner, "a/b/x.md", "x")
    await share(crew.owner, ruled, "private", folder=True)

    await remove(crew.owner)

    await put(crew.owner, f"{ruled}new.md", "n")
    after = await _sharing(crew.owner, ruled)
    assert (after["visibility"], after["inherited"]) == ("level", True)


async def test_folder_rule_stays_while_a_note_lives_under_it(crew: Crew) -> None:  # noqa: F811
    await put(crew.owner, "a/b/x.md", "x")
    await put(crew.owner, "a/y.md", "y")
    await share(crew.owner, "a/", "private", folder=True)

    await _delete_file(crew.owner)

    assert (await _sharing(crew.owner, "a/"))["visibility"] == "private"


@pytest.mark.parametrize("visibility", ["private", "restricted"])
async def test_reading_a_hidden_folders_sharing_is_audited(
    crew: Crew,  # noqa: F811
    visibility: str,
) -> None:
    await put(crew.alice, "secret/x.md", "x")
    shares = [("user", crew.ids["bob"], "view")] if visibility == "restricted" else []
    await share(crew.alice, "secret/", visibility, shares, folder=True)

    await _sharing(crew.alice, "secret/")
    assert await audit_rows("doc.break_glass_read") == []

    await _sharing(crew.owner, "secret/")
    rows = await audit_rows("doc.break_glass_read")
    assert [(row.target_type, row.target_name) for row in rows] == [("doc_folder", "secret")]


async def test_asking_about_a_folder_without_notes_is_not_a_break_glass_read(
    crew: Crew,  # noqa: F811
) -> None:
    await _sharing(crew.owner, "absent/")
    assert await audit_rows("doc.break_glass_read") == []
