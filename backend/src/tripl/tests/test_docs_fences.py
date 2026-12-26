"""Title, links and translation read a note's fenced code blocks the same way."""

from __future__ import annotations

import pytest

from tripl.services.docs.docs_fences import blank_fences, fence_spans
from tripl.services.docs.docs_frontmatter import parse_frontmatter
from tripl.services.docs.docs_links import extract_links
from tripl.services.docs.docs_translate_text import protect, restore

_INSIDE = "# Not the title\n[[event:inside]]"

#: Whole blocks: everything between the first and the last line is code.
_BLOCKS = {
    "backticks": f"```\n{_INSIDE}\n```",
    "tildes": f"~~~\n{_INSIDE}\n~~~",
    "info string": f"```md\n{_INSIDE}\n```",
    "longer closing": f"```\n{_INSIDE}\n`````",
    "indented fences": f"   ```\n{_INSIDE}\n  ```",
    "shorter fence inside": f"````\n```\n{_INSIDE}\n```\n# Nor this\n````",
    "one shorter fence inside": f"````\n```\n{_INSIDE}\n````",
    "other fence inside": f"~~~\n```\n{_INSIDE}\n~~~",
    "tildes inside backticks": f"```\n~~~\n{_INSIDE}\n```",
    "opening-like line inside": f"```\n```md\n{_INSIDE}\n```",
}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("block", _BLOCKS.values(), ids=_BLOCKS.keys())
def test_every_reader_skips_the_whole_block(block: str, newline: str) -> None:
    block = block.replace("\n", newline)
    body = newline.join(["Intro", block, "# Real title", "[[event:outside]]", ""])

    assert [body[start:end] for start, end in fence_spans(body)] == [block]
    assert parse_frontmatter(body, "note.md").title == "Real title"
    assert [link.target for link in extract_links(body)] == ["outside"]
    text, kept = protect(body)
    assert kept[0] == block
    assert restore(text, kept) == body


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_an_unclosed_block_runs_to_the_end(fence: str) -> None:
    body = f"Intro\n{fence}\n{_INSIDE}\n"
    assert fence_spans(body) == [(6, len(body))]
    assert parse_frontmatter(body, "folder/note.md").title == "note"
    assert extract_links(body) == []


def test_blanking_keeps_offsets_and_line_breaks() -> None:
    body = f"a\n{_BLOCKS['info string']}\nb\n```\nc\n```"
    blanked = blank_fences(body)
    assert len(blanked) == len(body)
    assert blanked.count("\n") == body.count("\n")
    assert blanked.split() == ["a", "b"]
