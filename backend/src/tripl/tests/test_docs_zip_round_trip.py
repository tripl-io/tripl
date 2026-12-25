"""A zip export imports back to the same paths, whatever folders the notes use."""

import io
import zipfile

import pytest
from httpx import AsyncClient

from tripl.tests._docs_helpers import create_project, get_doc, put_doc


@pytest.mark.parametrize(
    "paths",
    [
        ["guides/a.md", "guides/b.md"],
        ["guides/deep/a.md", "guides/deep/b.md"],
        ["guides/a.md"],
        ["a.md", "guides/b.md"],
        ["one/a.md", "two/b.md"],
        ["zip-src-docs/a.md"],
    ],
)
async def test_mirror_import_of_own_zip_export_changes_nothing(
    client: AsyncClient, paths: list[str]
) -> None:
    await create_project(client, "zip-src")
    for path in paths:
        await put_doc(client, "zip-src", path, f"note {path}")

    exported = await client.get(
        "/api/v1/projects/zip-src/docs/export", params={"scope": "project", "format": "zip"}
    )
    assert exported.status_code == 200, exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        assert all(name.startswith("zip-src-docs/") for name in archive.namelist())

    imported = await client.post(
        "/api/v1/projects/zip-src/docs/import/zip",
        params={"scope": "project", "mode": "mirror"},
        files={"file": ("docs.zip", exported.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert (body["created"], body["updated"], body["deleted"]) == ([], [], [])
    assert sorted(body["unchanged"]) == sorted(paths)
    for path in paths:
        await get_doc(client, "zip-src", path)
