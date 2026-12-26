"""One note names its scope and place the same way everywhere, and never fails to parse."""

from __future__ import annotations

import uuid

import pytest

from tripl.models.doc_file import DocFile
from tripl.models.project import Project
from tripl.services.docs import docs_store
from tripl.services.docs.docs_paths import DocScope

_BROKEN = "---\ntitle: [unclosed\n---\nbody"


def _doc(scope: DocScope, content: str = "body") -> DocFile:
    project = Project(id=uuid.uuid4(), organization_id=uuid.uuid4(), name="P", slug="p")
    doc = docs_store.new_doc(project, scope, "guides/setup.md")
    doc.content, doc.title, doc.description = content, "Stored title", "Stored description"
    doc.tags, doc.audience = ["a"], "agent"
    return doc


@pytest.mark.parametrize(
    ("scope", "location"),
    [
        ("project", "Project notes · guides/setup.md"),
        ("organization", "Organization notes · guides/setup.md"),
    ],
)
def test_a_note_knows_its_scope_and_location(scope: DocScope, location: str) -> None:
    doc = _doc(scope)
    assert (doc.scope, doc.location) == (scope, location)


@pytest.mark.parametrize("translation", [None, "translated", _BROKEN])
@pytest.mark.parametrize("original", ["original", _BROKEN])
def test_a_stored_text_is_always_readable(original: str, translation: str | None) -> None:
    text = original if translation is None else translation
    parsed = docs_store.safe_parse(_doc("project", original), translation)
    assert parsed.body == text
    if text == _BROKEN:
        assert (parsed.title, parsed.description) == ("Stored title", "Stored description")
        assert (parsed.tags, parsed.audience) == (["a"], "agent")
