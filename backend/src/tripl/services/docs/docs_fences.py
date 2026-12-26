"""Fenced code blocks in a note's Markdown: the one reading of where they are."""

from __future__ import annotations

import re

_LINE = re.compile(r"[^\r\n]+")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


def fence_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of the fenced code blocks, fences included.

    A block ends at a bare run of its own fence character at least as long as
    the one that opened it; an unclosed block runs to the end of the text.
    """
    spans: list[tuple[int, int]] = []
    fence: str | None = None
    start = 0
    for line in _LINE.finditer(text):
        match = _FENCE.match(line.group())
        if match is None:
            continue
        run = match.group(1)
        if fence is None:
            fence, start = run, line.start()
        elif run.startswith(fence) and not line.group()[match.end() :].strip():
            spans.append((start, line.end()))
            fence = None
    if fence is not None:
        spans.append((start, len(text)))
    return spans


def blank(text: str) -> str:
    """``text`` with every character but the newlines turned into a space.

    Blanking rather than deleting keeps offsets stable, so a link's ``start`` and
    ``end`` still index the original body.
    """
    return re.sub(r"[^\n]", " ", text)


def blank_fences(text: str) -> str:
    out: list[str] = []
    cursor = 0
    for start, end in fence_spans(text):
        out += [text[cursor:start], blank(text[start:end])]
        cursor = end
    return "".join([*out, text[cursor:]])
