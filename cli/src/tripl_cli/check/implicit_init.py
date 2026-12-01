"""The type a Swift implicit ``.init(…)`` builds, read from the declaration it initialises.

``let view: ScreenView = .init(screen: "home")`` writes no type before
``.init``: Swift infers it from the annotation. Where that annotation sits
right before the ``.init`` in the source, the scan reads the type from it, so
the call is a call of ``ScreenView`` as ``ScreenView.init(screen:)`` is. Three
places, all by their tokens alone:

* a constant, a variable or a stored property with its type and value
  (``let v: ScreenView = .init(…)``, also several in one ``let`` after a comma);
* a parameter's default value (``func f(view: ScreenView = .init(…))``);
* the whole body of a computed property (``var v: ScreenView { .init(…) }``)
  or a function returning the type (``func f() -> ScreenView { .init(…) }``).

The type is a dotted name whose last segment is capitalised (Swift naming
convention), optionally optional (``ScreenView?``). Anything else stays an
``.init`` of no known type: an argument (``track(.init(…))``, the parameter's
type is in another declaration), ``return .init(…)``, a generic or a tuple
type, an assignment to an existing variable (``view = .init(…)``) and
``Self``.
"""

from __future__ import annotations

from tripl_cli.check.lexer import IDENT, Token

# What may stand before a parameter's or a declared constant's name.
_DECLARING = frozenset({"let", "var"})


def implied_init_type(tokens: list[Token], name_index: int) -> str | None:
    """The type the implicit ``.init`` call named at ``tokens[name_index]`` builds; else None."""
    dot = name_index - 1
    if dot < 1 or tokens[name_index].text != "init" or not tokens[dot].is_punct("."):
        return None
    opener = tokens[dot - 1]
    if opener.is_punct("="):
        body = False
    elif opener.is_punct("{"):
        body = True
    else:
        return None
    index = dot - 2
    if index >= 0 and tokens[index].is_punct("?", "!"):
        index -= 1
    found = _type_name(tokens, index)
    if found is None:
        return None
    name, before = found
    if before < 0:
        return None
    introducer = tokens[before]
    if introducer.is_punct("->"):
        # A function's return type: only its body, never a value after `=`.
        return name if body else None
    if not introducer.is_punct(":") or before < 1 or tokens[before - 1].kind != IDENT:
        return None
    return name if _declares(tokens, before - 1, body) else None


def _type_name(tokens: list[Token], last: int) -> tuple[str, int] | None:
    """The dotted, capitalised type name ending at ``tokens[last]`` and the index before it."""
    if last < 0 or tokens[last].kind != IDENT:
        return None
    segments = [tokens[last].text]
    index = last - 1
    while index >= 1 and tokens[index].is_punct(".") and tokens[index - 1].kind == IDENT:
        segments.append(tokens[index - 1].text)
        index -= 2
    if index >= 0 and tokens[index].is_punct("."):
        return None  # `.Inner` after a call or a subscript: no name the scan can read.
    tail = segments[0]
    if not tail[:1].isupper() or tail == "Self":
        return None
    return ".".join(reversed(segments)), index


def _declares(tokens: list[Token], name: int, body: bool) -> bool:
    """Whether ``tokens[name]`` is a name being declared, not a label or a `case` pattern.

    A computed property's body follows ``var name: Type``. A value follows a
    ``let`` or ``var`` name, a name after a comma in one, or a parameter's
    name (after ``(`` or ``,``, behind an argument label or not).
    """
    before = tokens[name - 1] if name >= 1 else None
    if before is None:
        return False
    if body:
        return before.kind == IDENT and before.text == "var"
    if before.kind == IDENT and before.text in _DECLARING:
        return True
    if before.is_punct("(", ","):
        return True
    # `label name: Type = …`, a parameter with an argument label.
    return before.kind == IDENT and name >= 2 and tokens[name - 2].is_punct("(", ",")
