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
``Self``. A generic placeholder declared anywhere in the file
(``func log<Event: Trackable>(e: Event = .init(…))``) or a protocol's
associated type stays unknown too: its real type is chosen by the caller.
"""

from __future__ import annotations

from tripl_cli.check.lexer import IDENT, Token

# What may stand before a parameter's or a declared constant's name.
_DECLARING = frozenset({"let", "var"})
# What declares the name before a generic parameter list: `func f<T>`, `struct Box<T>`.
_GENERIC_OWNERS = frozenset({"func", "struct", "class", "enum", "actor", "protocol", "typealias"})
# What declares a generic parameter list right after itself: `init<T>(…)`, `subscript<T>(…)`.
_GENERIC_KEYWORDS = frozenset({"init", "subscript"})


def generic_parameters(tokens: list[Token]) -> frozenset[str]:
    """Every generic placeholder and associated type the file declares, by name.

    ``func log<Event: Trackable>`` declares ``Event``, ``struct Box<T, U>``
    declares ``T`` and ``U``, ``associatedtype Event`` declares ``Event``.
    """
    names: set[str] = set()
    for index, token in enumerate(tokens):
        if token.kind == IDENT and token.text == "associatedtype":
            if index + 1 < len(tokens) and tokens[index + 1].kind == IDENT:
                names.add(tokens[index + 1].text)
        elif token.is_punct("<") and _opens_generic_list(tokens, index):
            names.update(_generic_list(tokens, index))
    return frozenset(names)


def _opens_generic_list(tokens: list[Token], index: int) -> bool:
    """Whether the ``<`` at ``tokens[index]`` opens a declaration's generic parameters."""
    owner = index - 1
    if owner >= 1 and tokens[owner].is_punct("?", "!"):
        owner -= 1  # `init?<T>(…)`
    if owner < 0 or tokens[owner].kind != IDENT:
        return False
    if tokens[owner].text in _GENERIC_KEYWORDS:
        return True
    keyword = tokens[owner - 1] if owner >= 1 else None
    return keyword is not None and keyword.kind == IDENT and keyword.text in _GENERIC_OWNERS


def _generic_list(tokens: list[Token], opener: int) -> list[str]:
    """The names a generic parameter list opened at ``tokens[opener]`` declares."""
    names: list[str] = []
    depth = 1
    parens = 0  # a tuple in a constraint: `S: Sequence<(Int, Int)>`
    expect_name = True
    for index in range(opener + 1, len(tokens)):
        token = tokens[index]
        if token.is_punct("("):
            parens += 1
        elif token.is_punct(")"):
            if parens == 0:
                break  # not a generic parameter list after all
            parens -= 1
        elif token.is_punct("{", "}"):
            break
        elif parens:
            pass
        elif token.is_punct("<"):
            depth += 1
        elif token.is_punct(">"):
            depth -= 1
            if depth == 0:
                break
        elif depth == 1 and token.is_punct(","):
            expect_name = True
            continue
        elif depth == 1 and expect_name and token.kind == IDENT:
            names.append(token.text)
        expect_name = False
    return names


def implied_init_type(
    tokens: list[Token], name_index: int, generics: frozenset[str] = frozenset()
) -> str | None:
    """The type the implicit ``.init`` call named at ``tokens[name_index]`` builds; else None.

    ``generics`` are the file's generic placeholders (``generic_parameters``):
    a type named by one of them is no type the scan knows.
    """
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
    if before < 0 or _unknown(name, generics):
        return None
    introducer = tokens[before]
    if introducer.is_punct("->"):
        # A function's return type: only its body, never a value after `=`.
        return name if body else None
    if not introducer.is_punct(":") or before < 1 or tokens[before - 1].kind != IDENT:
        return None
    return name if _declares(tokens, before - 1, body) else None


def _unknown(name: str, generics: frozenset[str]) -> bool:
    """Whether a placeholder makes the dotted type ``name`` one the caller chooses.

    ``Self.ScreenView`` and ``T.Element`` are as unknown as ``Self`` and
    ``T``, and so is a qualified associated type the file declares.
    """
    segments = name.split(".")
    return segments[0] == "Self" or any(segment in generics for segment in segments)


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
