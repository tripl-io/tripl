"""Where a TypeScript or JavaScript file declares a function, and where its body is.

``symbols`` reads the strings each one returns; this module only finds them:

* ``function name(…) { … }``, annotated or not;
* a method of a class or an object literal, ``name(…) { … }``, with its
  modifiers (``static``, ``public`` …);
* a ``const`` set to a function: ``const name = (…) => …``, ``const name = x
  => …`` and ``const name = function (…) { … }``. A ``let`` or ``var`` can be
  set to another function before the call, so it is never read.

A function declared to return something other than ``string`` is found too,
marked unreadable, so a call of that name elsewhere is not read as another
function's strings. ``async`` functions and generators return no string and
are marked unreadable as well; getters and setters are left out (they are
not called with ``()``).

An unannotated function may also return nothing, so its body is read only
when it ends in a ``return`` and holds no nested function (whose ``return``
would be counted as its own): ``Body.complete`` says so.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from tripl_cli.check.calls import matching
from tripl_cli.check.lexer import IDENT, STRING, Token

# Names that take `(…) {` and are no method: statements, and `constructor`.
_NOT_METHODS = frozenset(
    {"if", "for", "while", "switch", "catch", "with", "function", "constructor", "super"}
    | {"return", "typeof", "await", "new", "else", "do", "get", "set", "async", "yield"}
)
# Modifiers that may stand before a method's name.
_MODIFIERS = frozenset(
    {"static", "public", "private", "protected", "override", "readonly", "abstract", "declare"}
    | {"export", "default"}
)
_STRING_TYPES = frozenset({"string", "String"})
# Tokens after `string` that make the return type another one: `string | undefined`, `string[]`.
_TYPE_GOES_ON = ("|", "&", "[", "<", ".", "?")
# Methods every JavaScript value has: a call of one on anything (`err.toString()`)
# is most often the built-in, which the scan never sees, so a project method of
# that name is not read in its place.
_BUILT_IN_METHODS = frozenset({"toString", "toLocaleString", "valueOf", "toJSON"})
# Tokens a type parameter list `<…>` may hold; anything else (`;`, `(`, `{`,
# an operator) means the `<` was a comparison, and the scan stops there. Only
# so many tokens are looked at, so a `<` never costs more than a few steps.
_TYPE_PARAMETER_PUNCT = frozenset({"<", ">", ">>", ",", ".", "[", "]", "|", "&", "=", "?"})
_TYPE_PARAMETERS_MAX = 64
# Words before `(` that open a block of the same function, not a method of its own.
_CONTROL = frozenset({"if", "for", "while", "switch", "catch", "with", "return"})
# What stands before `function` when it starts an expression, whose name is
# seen only inside the function itself: `x = function name() {…}`.
_EXPRESSION_BEFORE = frozenset({"=", "(", ",", ":", "?", "[", "!", "||", "&&", "??", "=>", "+"})
_EXPRESSION_WORDS = frozenset({"return", "yield", "await", "new", "typeof", "void"})
# What may follow an arrow function's expression body when that body is a
# single string literal: the end of the statement, or of what holds it.
_EXPRESSION_ENDS = (";", "}", ",", ")")
# Words that go on with an expression after a string literal.
_GOES_ON = frozenset({"as", "in", "instanceof", "satisfies"})


@dataclass(frozen=True, slots=True)
class Function:
    """One declared function: its name and where its returned value is written."""

    name: str
    # The index of the `{` opening a block body, or of an expression body's
    # first token; -1 when the function is not read (async, a generator, a
    # return type that is no string, a shape not followed).
    body: int
    block: bool = True
    # Declared `: string`: every `return` must be a literal, as in Kotlin.
    annotated: bool = False

    @property
    def readable(self) -> bool:
        return self.body >= 0


def functions(tokens: list[Token]) -> Iterator[Function]:
    """Every function ``tokens`` declares, in order."""
    for position, token in enumerate(tokens):
        if token.kind != IDENT:
            continue
        following = tokens[position + 1] if position + 1 < len(tokens) else None
        if following is None:
            break
        if token.text == "function" and following.kind == IDENT:
            if not _in_expression(tokens, position):
                declared = _declared(
                    tokens, following.text, position + 2, _async_before(tokens, position)
                )
                if declared is not None:
                    yield declared
        elif (
            token.text == "function"
            and following.is_punct("*")
            and position + 2 < len(tokens)
            and tokens[position + 2].kind == IDENT
        ):
            yield Function(tokens[position + 2].text, -1)  # a generator returns an iterator
        elif (
            token.text in ("let", "var")
            and following.kind == IDENT
            and position + 2 < len(tokens)
            and tokens[position + 2].is_punct("=")
        ):
            # A binding that may be reassigned: a call of it is never read.
            found = _assigned(tokens, following.text, position + 3)
            if found is not None:
                yield Function(following.text, -1)
        elif (
            token.text == "const"
            and following.kind == IDENT
            and position + 2 < len(tokens)
            and tokens[position + 2].is_punct("=")
        ):
            found = _assigned(tokens, following.text, position + 3)
            if found is not None:
                yield found
        elif (
            following.is_punct("(", "<")
            and _method_start(tokens, position)
            and _has_body(tokens, position + 1)
        ):
            declared = _declared(tokens, token.text, position + 1, _async_before(tokens, position))
            if declared is not None and token.text in _BUILT_IN_METHODS:
                declared = Function(token.text, -1)
            if declared is not None:
                yield declared


def complete(tokens: list[Token], open_index: int) -> bool:
    """The block at ``open_index`` ends in ``return <literal>`` and nests no function."""
    close = matching(tokens, open_index)
    body = tokens[open_index + 1 : close]
    if any(token.is_ident("function", "yield") or token.is_punct("=>") for token in body):
        return False
    if _nests_method(body):
        return False
    last: int | None = None
    depth = 0
    for index, token in enumerate(body):
        if token.is_punct("(", "[", "{"):
            depth += 1
        elif token.is_punct(")", "]", "}"):
            depth -= 1
        elif depth == 0 and token.is_ident("return"):
            last = index
    if last is None or last + 1 >= len(body) or body[last + 1].kind != STRING:
        return False
    # Every `return` gives a whole literal: not `"ab"[key]` or `"a" && b`.
    returns = [index for index, token in enumerate(body) if token.is_ident("return")]
    if not all(lone_string(body, index + 1) for index in returns):
        return False
    return all(token.is_punct(";") for token in body[last + 2 :])


def nested_bodies(tokens: list[Token], open_index: int) -> tuple[tuple[int, int], ...]:
    """The bodies of the functions the block at ``open_index`` nests, as ``(open, close)``.

    An arrow's ``=> {``, a ``function (…) {`` expression, and a method
    ``name(…) [: type] {`` of an object literal or a class: a ``return`` in
    one of them is that function's, not the block's.
    """
    close = matching(tokens, open_index)
    found: list[tuple[int, int]] = []
    index = open_index + 1
    while index < close:
        token = tokens[index]
        body: int | None = None
        if token.is_punct("=>") and index + 1 < close and tokens[index + 1].is_punct("{"):
            body = index + 1
        elif token.is_punct("(") and _names_function(tokens[index - 1]):
            body = _body_after(tokens, index)
        if body is not None and body < close:
            end = matching(tokens, body)
            found.append((body, end))
            index = end + 1
            continue
        index += 1
    return tuple(found)


def _names_function(token: Token) -> bool:
    """``token`` before ``(`` names a function: ``function``, a method's name, ``<T>``."""
    if token.kind == IDENT:
        return token.text not in _CONTROL
    return token.is_punct(">")


def _body_after(tokens: list[Token], position: int) -> int | None:
    """Where the body opens after the parameters at ``position`` and a return type, if any."""
    position = matching(tokens, position) + 1
    if position < len(tokens) and tokens[position].is_punct(":"):
        position += 1
        if position < len(tokens) and tokens[position].is_punct("{"):
            position = matching(tokens, position) + 1
        while position < len(tokens) and (
            tokens[position].kind in (IDENT, STRING)
            or tokens[position].is_punct("<", ">", "|", "&", ".", "[", "]", "?", ",")
        ):
            position += 1
    if position < len(tokens) and tokens[position].is_punct("{"):
        return position
    return None


def _nests_method(body: list[Token]) -> bool:
    """``body`` declares a method of its own (``inner() { … }``), whose ``return`` is not ours."""
    for index, token in enumerate(body):
        if not token.is_punct("(") or index == 0:
            continue
        name = body[index - 1]
        if name.kind != IDENT or name.text in _CONTROL:
            continue
        close = matching(body, index)
        if close + 1 < len(body) and body[close + 1].is_punct("{", ":"):
            return True
    return False


def lone_string(tokens: list[Token], position: int) -> bool:
    """``tokens[position]`` is a string literal the expression does not go on past."""
    if position >= len(tokens) or tokens[position].kind != STRING:
        return False
    if position + 1 >= len(tokens):
        return True
    after = tokens[position + 1]
    if after.kind == IDENT:
        return after.text not in _GOES_ON
    return after.is_punct(*_EXPRESSION_ENDS)


def _async_before(tokens: list[Token], position: int) -> bool:
    return position > 0 and tokens[position - 1].is_ident("async")


def _in_expression(tokens: list[Token], position: int) -> bool:
    """The ``function`` at ``position`` starts an expression, not a declaration."""
    before = position - 1
    if before >= 0 and tokens[before].is_ident("async"):
        before -= 1
    if before < 0:
        return False
    previous = tokens[before]
    if previous.kind == IDENT:
        return previous.text in _EXPRESSION_WORDS
    return previous.is_punct(*_EXPRESSION_BEFORE)


def _past_type_parameters(tokens: list[Token], position: int) -> int:
    """The index past a ``<…>`` type parameter list at ``position``; -1 if it is none.

    ``position`` holds no ``<``: it is returned unchanged.
    """
    if position >= len(tokens) or not tokens[position].is_punct("<"):
        return position
    depth = 0
    for index in range(position, min(len(tokens), position + _TYPE_PARAMETERS_MAX)):
        token = tokens[index]
        if token.kind == IDENT or token.kind == STRING:
            continue
        if not token.is_punct(*_TYPE_PARAMETER_PUNCT):
            return -1
        if token.text == "<":
            depth += 1
        elif token.text in (">", ">>"):
            depth -= len(token.text)
            if depth <= 0:
                return index + 1 if depth == 0 else -1
    return -1


def _method_start(tokens: list[Token], name: int) -> bool:
    """``tokens[name]`` names a method: no keyword, first in a class or object body."""
    if tokens[name].text in _NOT_METHODS:
        return False
    before = name - 1
    while before >= 0 and tokens[before].kind == IDENT and tokens[before].text in _MODIFIERS:
        before -= 1
    if before >= 0 and tokens[before].is_ident("async"):
        return True  # read as a method, then marked unreadable
    return before < 0 or tokens[before].is_punct("{", "}", ";", ",")


def _has_body(tokens: list[Token], position: int) -> bool:
    """``(…)`` at ``position`` (after type parameters) is followed by a body: a declaration.

    A call at the start of a statement (``step();``) has none. A return type
    in between is skipped: names, ``<…>``, ``|``, ``.``, ``[]``, ``?``,
    string literals, or one object type ``{ … }``.
    """
    position = _past_type_parameters(tokens, position)
    if position < 0 or position >= len(tokens) or not tokens[position].is_punct("("):
        return False
    return _body_after(tokens, position) is not None


def _declared(tokens: list[Token], name: str, position: int, is_async: bool) -> Function | None:
    """A ``name(…) [: type] { … }`` function whose parameters open at ``position``.

    None for a signature with no body: an overload, a ``declare function``
    or an abstract method, which leave the call to the body that has one.
    """
    position = _past_type_parameters(tokens, position)
    if position < 0 or position >= len(tokens) or not tokens[position].is_punct("("):
        return Function(name, -1)
    after = matching(tokens, position) + 1
    if not _has_body(tokens, position):
        return None
    if is_async:
        return Function(name, -1)
    annotated, after = _return_type(tokens, after)
    if annotated is None or after >= len(tokens) or not tokens[after].is_punct("{"):
        return Function(name, -1)
    return Function(name, after, annotated=annotated)


def _assigned(tokens: list[Token], name: str, position: int) -> Function | None:
    """``const name = …`` when ``…`` is a function; None when it is no function."""
    if position >= len(tokens):
        return None
    first = tokens[position]
    if first.is_ident("async"):
        following = tokens[position + 1] if position + 1 < len(tokens) else None
        if following is not None and (following.is_ident("function") or following.is_punct("(")):
            return Function(name, -1)
        if (
            following is not None
            and following.kind == IDENT
            and position + 2 < len(tokens)
            and tokens[position + 2].is_punct("=>")
        ):
            return Function(name, -1)  # `async x => …` returns a promise
        return None
    if first.is_ident("function"):
        start = position + 1
        if start < len(tokens) and tokens[start].kind == IDENT:
            start += 1  # a named function expression
        if start < len(tokens) and tokens[start].is_punct("*"):
            return Function(name, -1)
        return _declared(tokens, name, start, False)
    if first.is_punct("("):
        arrow = matching(tokens, position) + 1
    elif first.kind == IDENT and position + 1 < len(tokens) and tokens[position + 1].is_punct("=>"):
        arrow = position + 1
    else:
        return None
    annotated, arrow = _return_type(tokens, arrow)
    if arrow >= len(tokens) or not tokens[arrow].is_punct("=>"):
        return None if annotated is not None else Function(name, -1)
    if annotated is None:
        return Function(name, -1)
    body = arrow + 1
    if body < len(tokens) and tokens[body].is_punct("{"):
        return Function(name, body, annotated=annotated)
    return Function(name, body, block=False, annotated=annotated)


def _return_type(tokens: list[Token], position: int) -> tuple[bool | None, int]:
    """Past an optional ``: type``: whether it is ``string`` (None if another), and where.

    ``string | undefined``, ``string[]`` or ``string.Foo`` only start with
    ``string``: another type.
    """
    if position >= len(tokens) or not tokens[position].is_punct(":"):
        return False, position
    if position + 1 < len(tokens) and tokens[position + 1].text in _STRING_TYPES:
        following = position + 2
        if following < len(tokens) and tokens[following].is_punct(*_TYPE_GOES_ON):
            return None, position
        return True, following
    return None, position
