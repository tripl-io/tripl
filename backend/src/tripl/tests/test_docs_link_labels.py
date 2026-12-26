"""Inline code inside a link's label survives parsing and saving."""

import pytest
from httpx import AsyncClient

from tripl.services.docs.docs_links import extract_links
from tripl.tests._docs_helpers import create_project, put_doc

LABELS = [
    "the `events` table",
    "`events`",
    "`events` first",
    "last comes `events`",
    "`a` and `b`",
    "``a ` tick`` inside",
    "a `]` bracket",
]
TARGETS = [
    "doc:guides/intro.md",
    "doc:guides/intro.md#start",
    "event:signup",
    "field:checkout/amount",
    "user:0f1e2d3c-4b5a-4968-8776-655443322110",
]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("label", LABELS)
def test_the_label_keeps_its_inline_code(target: str, label: str) -> None:
    raw = f"[[{target}|{label}]]"
    [link] = extract_links(f"`code` before {raw} after")
    assert (link.label, link.raw) == (label, raw)


async def test_saving_a_path_link_keeps_the_label(client: AsyncClient) -> None:
    await create_project(client, "labels")
    target = await put_doc(client, "labels", "guides/intro.md", "# Intro\n")
    body = "".join(f"[[doc:guides/intro.md|{label}]]\n" for label in LABELS)

    written = await put_doc(client, "labels", "index.md", body)

    assert written["content"] == body.replace("guides/intro.md", target["id"])
