"""The branches of a Java or Swift ``switch`` expression, and of a fallback chain.

``values.Evaluator._conditional`` reads each branch these return as a value,
as it reads an ``if`` or a ``when``:

* Java's arrow form, ``switch (x) { case A -> "a"; case B, C -> { yield "b"; }
  default -> "c"; }``. The colon form, whose cases fall through into each
  other, is not read.
* Swift's ``switch x { case .a: "a" case .b, .c: "b" default: "c" }``, and
  ``@unknown default:``.
* Kotlin's ``a ?: b`` and Swift's ``a ?? b``, chained or not: either side may
  be the value.

A branch that only throws (``default -> throw …;``, Swift ``default: throw
…``) yields no value and is left out; one that calls ``fatalError()`` is a
call, read as any other, and leaves the value dynamic. Each function
returns None when ``span`` is not its form, and an empty list when it is one
these do not read.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

from tripl_cli.check.calls import matching
from tripl_cli.check.lexer import PUNCT, Token

_OPENING = ("(", "[", "{")
_CLOSING = (")", "]", "}")


def java_switch(span: list[Token]) -> list[list[Token]] | None:
    """The results of Java's arrow-form ``switch (x) { case A -> r; … }``."""
    body = _switch_body(span, 1, needs_parens=True)
    if body is None:
        return None
    branches: list[list[Token]] = []
    position = 0
    while position < len(body):
        if not body[position].is_ident("case", "default"):
            return []
        arrow = _next_top_level(body, position + 1, lambda token: token.is_punct("->", ";", ":"))
        if arrow is None or not body[arrow].is_punct("->"):
            return []  # the colon form, or no result
        start = arrow + 1
        if start < len(body) and body[start].is_punct("{"):
            close = matching(body, start)
            block = body[start + 1 : close]
            if block and block[0].is_ident("throw"):
                position = close + 1
                continue
            if len(block) < 3 or not block[0].is_ident("yield") or not block[-1].is_punct(";"):
                return []
            result = block[1:-1]
            position = close + 1
        else:
            end = _next_top_level(body, start, lambda token: token.is_punct(";"))
            if end is None:
                return []
            result = body[start:end]
            position = end + 1
            if result and result[0].is_ident("throw"):
                continue
        if not result or any(token.is_punct(";") for _, token in _top_level(result)):
            return []
        branches.append(result)
    return branches


def swift_switch(span: list[Token]) -> list[list[Token]] | None:
    """The results of Swift's ``switch x { case .a: r … default: r }``."""
    body = _switch_body(span, 1, needs_parens=False)
    if body is None:
        return None
    starts = [
        index
        for index, token in _top_level(body)
        if token.is_ident("case", "default")
        and not (index > 0 and body[index - 1].is_punct("."))  # `.case` is a member
    ]
    if not starts or starts[0] != 0 and not _unknown(body, starts[0]):
        return []
    branches: list[list[Token]] = []
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(body)
        if number + 1 < len(starts) and _unknown(body, end):
            end -= 2  # `@unknown default:`
        colon = _next_top_level(body, start + 1, lambda token: token.is_punct(":"))
        if colon is None or colon >= end:
            return []
        result = body[colon + 1 : end]
        if not result:
            return []
        if not result[0].is_ident("throw"):
            branches.append(result)
    return branches


def fallbacks(span: list[Token], language: str) -> list[list[Token]] | None:
    """The operands of Kotlin's ``a ?: b ?: c`` or Swift's ``a ?? b``."""
    if language not in ("kotlin", "swift"):
        return None
    cuts: list[tuple[int, int]] = []  # each operator's first index and length
    for index, token in _top_level(span):
        if token.is_punct("->", "=>"):
            return None  # a lambda: its body is not the value
        if language == "swift" and token.is_punct("??"):
            cuts.append((index, 1))
        elif (
            language == "kotlin"
            and token.is_punct("?")
            and index + 1 < len(span)
            and span[index + 1].is_punct(":")
            and span[index + 1].offset == token.end
        ):
            cuts.append((index, 2))
    if not cuts:
        return None
    operands: list[list[Token]] = []
    last = 0
    for index, length in cuts:
        operands.append(span[last:index])
        last = index + length
    operands.append(span[last:])
    return operands if all(operands) else []


def _switch_body(span: list[Token], position: int, *, needs_parens: bool) -> list[Token] | None:
    """The tokens inside a ``switch``'s braces, which must end ``span``; None if it is no switch."""
    if needs_parens:
        if position >= len(span) or not span[position].is_punct("("):
            return None
        position = matching(span, position) + 1
    else:
        while position < len(span) and not span[position].is_punct("{"):
            position += 1
    if position >= len(span) or not span[position].is_punct("{"):
        return None
    if matching(span, position) != len(span) - 1:
        return None
    return span[position + 1 : -1]


def _unknown(body: Sequence[Token], index: int) -> bool:
    """``body[index]`` is the ``default`` of ``@unknown default``."""
    return (
        index >= 2
        and body[index].is_ident("default")
        and body[index - 1].is_ident("unknown")
        and body[index - 2].is_punct("@")
    )


def _next_top_level(body: list[Token], start: int, wanted: Callable[[Token], bool]) -> int | None:
    """The index of the first top-level token from ``start`` that ``wanted`` accepts."""
    for index, token in _top_level(body[start:]):
        if wanted(token):
            return start + index
    return None


def _top_level(span: Sequence[Token]) -> Iterator[tuple[int, Token]]:
    """``(index, token)`` for each token of ``span`` outside every bracket pair."""
    depth = 0
    for index, token in enumerate(span):
        if token.kind == PUNCT and token.text in _OPENING:
            depth += 1
        elif token.kind == PUNCT and token.text in _CLOSING:
            depth -= 1
        elif depth == 0:
            yield index, token
