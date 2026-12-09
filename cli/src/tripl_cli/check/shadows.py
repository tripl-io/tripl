"""Where a parameter or a local hides a constant of its name.

A bare ``screen`` the run's symbol index knows as a file-scope constant is
that constant only where nothing nearer binds the name: inside ``fun
show(screen: String)``, ``{ screen -> … }`` or after ``const screen =
getIt()`` it is the parameter or the local, and its value is whatever the
caller passed. ``bindings`` lists, per name, every place in one file that
binds it so, and from which token on the binding is in reach;
``FilePlaces.hides`` asks whether one of them reaches a use.

What binds a name here:

* a local declared with Kotlin's ``val``/``var``, Swift's ``let``/``var`` or
  TypeScript's ``const``/``let``/``var`` (each name of a
  destructuring, and each name in a Swift ``case let .some(name)`` pattern),
  a Java typed local (``String name = …``), unless it is declared at the
  file's top level or straight in a type's body: that is the constant itself,
  or a type's member, which ``values.Evaluator`` reads on its own; a Kotlin
  primary constructor's ``val``/``var`` property, in its class's body only;
* a parameter of a ``fun``, ``func`` or ``function`` (a named one or not), of
  a Java method, of a TypeScript arrow (``(a, b) =>``, ``a =>``), a Kotlin
  lambda (``{ a, b -> }``), a Java lambda (``(a) ->``, ``a ->``), a Swift
  closure (``{ a, b in }``);
* a loop's variable (Kotlin ``for (a in …)``, Swift ``for a in``; the
  TypeScript ``for (const a of …)`` is a ``const``), a ``catch`` clause's
  name.

A binding is in reach from where it is made (a parameter's or a loop
variable's from its group's closing bracket, a function's parameter's from its
body's ``{``) to the end of the block or group that holds it. A Swift
``if let``, ``while let``, ``if case let`` or ``for … in`` binding is in
reach in that statement's body only, and a ``switch`` case's ``let`` up to
the next ``case``. A function with
no body (an overload signature, an interface's or a protocol's requirement, an
abstract method) binds nothing, and nor does a named one with an expression
body, which ``scopes`` bounds on its own. A body written with no braces (an
arrow's or a lambda's expression, a loop's one statement) ends where
``scopes.expression_end`` ends it: at the end of its line, unless the line
goes on. Where it errs, it errs toward hiding, which only ever leaves a value
dynamic that a constant could have read.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from tripl_cli.check.calls import closers
from tripl_cli.check.lexer import IDENT, PUNCT, Token
from tripl_cli.check.scopes import body_after, expression_end

# The words that declare a local, per language: Kotlin's `x?.let { … }` is a call.
_LOCAL_KEYWORDS: dict[str, frozenset[str]] = {
    "kotlin": frozenset({"val", "var"}),
    "swift": frozenset({"let", "var"}),
    "ts": frozenset({"const", "let", "var"}),
}
_FUNCTION_KEYWORDS = {"kotlin": "fun", "swift": "func", "ts": "function"}
_OPENERS = ("(", "[", "{")
_CLOSERS = (")", "]", "}")
# Words a Java statement starts with that are no type: `return name;` declares nothing.
_JAVA_NOT_TYPES = frozenset(
    {
        "return",
        "new",
        "throw",
        "case",
        "else",
        "yield",
        "assert",
        "instanceof",
        "default",
        "break",
        "continue",
        "do",
        "this",
        "super",
        "package",
        "import",
    }
)
_JAVA_AFTER_NAME = ("=", ";", ":", ",", ")")
# Before a Java `(` that opens no method's parameters.
_JAVA_NOT_METHODS = frozenset({"if", "for", "while", "switch", "catch", "synchronized", "try"})
# What a Java generic type's `<…>` holds, walking back from its `>`.
_JAVA_TYPE_PUNCT = (",", ".", "<", ">", "[", "]", "&", "?")
# What a lambda's or a closure's parameters may hold, walking back from its arrow.
_LAMBDA_PUNCT = (",", "(", ")", ":", ".", "?", "<", ">", "[", "]", "->")
_MAX_LAMBDA = 32
# The words that start a TypeScript type's body, which declares members, not locals.
_TS_TYPES = frozenset({"class", "interface", "namespace", "module", "enum"})
_TS_HEADER = 48
# What no expression holds outside brackets: where one starts, an arrow's body ended.
_DECLARATIONS = frozenset(
    {"function", "const", "let", "var", "class", "export", "import", "return", "if", "for"}
)


Binding = tuple[int, int, int]
# Before the `(` of a statement's header whose body may be one statement with no braces.
_HEADERS = frozenset({"for", "while", "if", "catch", "when"})


def bindings(
    tokens: Sequence[Token], language: str, type_braces: frozenset[int], source: str
) -> dict[str, list[Binding]]:
    """Per name: ``(position, start, end)`` of each binding, by position.

    ``position`` is the binding name's token index; the binding is in reach
    after token ``start`` and before token ``end`` (see ``reaches``), which
    bounds a body written with no braces: an arrow's or a lambda's
    expression, a loop's one statement. ``type_braces`` are the token
    indexes of the ``{`` of each type body (``symbols.type_bodies``); for
    TypeScript the class, interface, namespace and enum bodies are found here.
    ``source`` is the text ``tokens`` came from (``scopes.body_after``).
    """
    if language not in ("kotlin", "swift", "ts", "java"):
        return {}
    tokens = list(tokens)
    closes = closers(tokens)
    parents = _parents(tokens, closes)
    if language == "ts":
        type_braces = type_braces | _ts_type_braces(tokens)
    found: dict[str, list[Binding]] = {}

    def start_of(position: int) -> int:
        # Out of the `[` groups around it (a destructuring), then out of one `(`
        # (a loop's, a condition's or a constructor's header): in reach from
        # where they close.
        start = position
        while parents[start] >= 0 and tokens[parents[start]].is_punct("["):
            start = closes[parents[start]]
            if start >= len(tokens):
                return len(tokens)
        if parents[start] >= 0 and tokens[parents[start]].is_punct("("):
            start = closes[parents[start]]
        return min(start, len(tokens))

    def bind(
        position: int,
        *,
        declared: bool = False,
        start: int | None = None,
        end: int | None = None,
        expression: bool = False,
    ) -> None:
        if declared:
            parent = parents[position]
            if parent < 0 or parent in type_braces:
                return  # a file-scope declaration, or a type's member
        if start is None:
            start = start_of(position)
        found.setdefault(tokens[position].text, []).append(
            (position, start, end_of(start, expression=expression) if end is None else end)
        )

    def end_of(start: int, *, expression: bool) -> int:
        """Where a body written with no braces after ``tokens[start]`` ends, else past the end.

        An arrow's or a lambda's expression (``expression``), or the one
        statement after a loop's or a condition's header ``)``. A body in
        braces is bounded by ``reaches``.
        """
        after = start + 1
        if after >= len(tokens) or tokens[after].is_punct("{"):
            return len(tokens)
        if not expression:
            opening = _opening(closes, start) if tokens[start].is_punct(")") else None
            if opening is None or opening == 0 or not tokens[opening - 1].is_ident(*_HEADERS):
                return len(tokens)
            return expression_end(tokens, source, start, language, closes)
        return min(
            expression_end(tokens, source, start, language, closes),
            _statement_end(tokens, closes, start),
        )

    def bind_all(
        first: int,
        last: int,
        *,
        kind: str | None = None,
        start: int | None = None,
        end: int | None = None,
    ) -> None:
        """Each name the destructuring between ``first`` and ``last`` binds."""
        last = min(last, len(tokens))
        if start is None:
            start = start_of(min(last, len(tokens) - 1))
        kind = kind or tokens[first - 1].text
        for inner in _pattern_names(tokens, closes, first, last, kind):
            bind(inner, start=start, end=end)

    def bind_parameters(
        first: int,
        last: int,
        *,
        climb: bool = False,
        start: int | None = None,
        expression: bool = False,
    ) -> None:
        """The names in the parameters between ``first`` and ``last`` (exclusive).

        In reach from ``start``, else from ``last`` (the list's ``)``, the
        arrow), or from where the group around ``last`` closes (``climb``: a
        loop's header).
        """
        if last >= len(tokens):
            return
        if start is None:
            start = start_of(last) if climb else last
        for position in _parameter_names(tokens, closes, first, last):
            bind(position, start=start, expression=expression)

    def body_start(close: int) -> int | None:
        """Where the parameters of the list closing at ``close`` are in reach from.

        The token before the body's ``{``, which ``reaches`` then holds them
        to; None for a signature with no body, or with an expression body.
        """
        body = body_after(tokens, closes, source, language, close + 1)
        if body is None or not tokens[body[0]].is_punct("{"):
            return None
        return body[0] - 1

    function_keyword = _FUNCTION_KEYWORDS.get(language)
    local_keywords = _LOCAL_KEYWORDS.get(language, frozenset())
    for index, token in enumerate(tokens):
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        if token.kind == IDENT:
            text = token.text
            if (
                text in local_keywords
                and following is not None
                and not (index > 0 and tokens[index - 1].is_punct(".", "?."))
            ):
                if language == "kotlin" and _constructor_property(tokens, parents, index):
                    # A class's property: in reach in the class's body only, if it has one.
                    start = body_start(closes[parents[index]])
                    if start is not None and following.kind == IDENT:
                        bind(index + 1, start=start)
                    continue
                # Swift's `if let`, `while let`, `case let`: in reach in that body only.
                start, end = (
                    _swift_scope(tokens, closes, parents, index)
                    if language == "swift"
                    else (None, None)
                )
                if following.kind == IDENT:
                    bind(index + 1, declared=True, start=start, end=end)
                elif following.is_punct("(", "[", "{"):
                    close = closes[index + 1]
                    if parents[index] < 0 or parents[index] in type_braces:
                        continue
                    bind_all(index + 2, close, start=start, end=end)
                if language == "swift":
                    _swift_pattern(tokens, closes, index, bind_all, start=start, end=end)
            elif text == function_keyword:
                opening = _parameter_list(tokens, index + 1)
                if opening is not None and closes[opening] < len(tokens):
                    start = body_start(closes[opening])
                    if start is not None:
                        bind_parameters(opening + 1, closes[opening], start=start)
                    elif opening == index + 1:
                        # An anonymous `fun(x) = …`: to where the group around it closes.
                        bind_parameters(opening + 1, closes[opening])
            elif (
                text == "catch"
                and following is not None
                and following.is_punct("(")
                and index + 2 < len(tokens)
                and tokens[index + 2].kind == IDENT
            ):
                bind(index + 2)
            elif text == "in" and language in ("kotlin", "swift"):
                _loop_or_closure(tokens, closes, index, language, bind_parameters)
            if (
                language == "java"
                and index > 0
                and following is not None
                and following.is_punct(*_JAVA_AFTER_NAME)
                and _java_typed(tokens, index)
            ):
                parent = parents[index]
                if _java_parameter(tokens, closes, parent):
                    start = body_start(closes[parent])
                    if start is not None:
                        bind(index, start=start)
                else:
                    bind(index, declared=True)
        elif token.kind == PUNCT:
            if token.text == "=>" and language == "ts":
                _arrow(tokens, closes, index, bind, bind_parameters)
            elif token.text == "->" and language in ("kotlin", "java"):
                _lambda(tokens, closes, parents, index, language, bind, bind_parameters)
    for positions in found.values():
        positions.sort()
    return found


def reaches(
    tokens: Sequence[Token], closes: Sequence[int], start: int, end: int, index: int
) -> bool:
    """Whether the binding ``(…, start, end)`` of ``bindings`` is in reach at token ``index``.

    After ``start`` and before ``end``, and up to where the block or group
    open at ``start`` closes; when a block follows ``start`` (a function's,
    a loop's or an arrow's body), up to where that block closes.
    """
    if not start < index < end:
        return False
    position = start + 1
    if position < len(tokens) and tokens[position].is_punct("{"):
        return index < closes[position]
    while position < index:
        token = tokens[position]
        if token.kind == PUNCT:
            if token.text in _OPENERS:
                close = closes[position]
                position = position + 1 if close >= index else close + 1
                continue
            if token.text in _CLOSERS:
                return False
        position += 1
    return True


def _statement_end(tokens: Sequence[Token], closes: Sequence[int], start: int) -> int:
    """The first ``;`` or ``,`` outside brackets after ``start``, or where a declaration starts."""
    position = start + 1
    while position < len(tokens):
        token = tokens[position]
        if token.kind == PUNCT:
            if token.text in _OPENERS:
                position = closes[position] + 1
                continue
            if token.text in (";", ",", *_CLOSERS):
                return position
        elif token.kind == IDENT and token.text in _DECLARATIONS:
            return position
        position += 1
    return len(tokens)


def _parents(tokens: Sequence[Token], closes: Sequence[int]) -> list[int]:
    """Per token index: the index of the innermost bracket open around it, else -1."""
    parents = [-1] * len(tokens)
    stack: list[int] = []
    for index, token in enumerate(tokens):
        while stack and closes[stack[-1]] <= index:
            stack.pop()
        parents[index] = stack[-1] if stack else -1
        if token.kind == PUNCT and token.text in _OPENERS and closes[index] < len(tokens):
            stack.append(index)
    return parents


def _constructor_property(tokens: Sequence[Token], parents: Sequence[int], index: int) -> bool:
    """The Kotlin ``val``/``var`` at ``index`` declares a primary constructor's property.

    It sits straight in a ``(`` that is no ``when (val x = …)`` subject's.
    """
    opening = parents[index]
    return (
        opening > 0 and tokens[opening].is_punct("(") and not tokens[opening - 1].is_ident("when")
    )


def _java_typed(tokens: Sequence[Token], index: int) -> bool:
    """A type is written right before ``tokens[index]``: ``String a``, ``List<T> a``, ``T[] a``.

    A ``>`` closes type arguments only back to a ``<`` right after a name with
    nothing but names and type punctuation between, so ``n > LIMIT`` is a
    comparison; a ``]`` is a type's only as ``[]``.
    """
    before = tokens[index - 1]
    if before.kind == IDENT:
        return before.text not in _JAVA_NOT_TYPES
    if before.is_punct("]"):
        return index >= 2 and tokens[index - 2].is_punct("[")
    if not before.is_punct(">"):
        return False
    depth = 0
    for position in range(index - 1, -1, -1):
        token = tokens[position]
        if token.is_punct(">"):
            depth += 1
        elif token.is_punct("<"):
            depth -= 1
            if depth == 0:
                return position > 0 and tokens[position - 1].kind == IDENT
        elif token.is_punct("?"):
            if not tokens[position - 1].is_punct("<", ","):
                return False  # a ternary's `?`, not a wildcard's
        elif token.kind != IDENT and not token.is_punct(*_JAVA_TYPE_PUNCT):
            return False
    return False


def _java_parameter(tokens: Sequence[Token], closes: Sequence[int], parent: int) -> bool:
    """The ``(`` at ``parent`` opens a Java method's or constructor's parameters.

    Not a statement's header (``catch (E e)``), nor a record pattern
    (``case Point(int x) ->``), whose names are in reach past its ``->``.
    """
    if parent < 1 or not tokens[parent].is_punct("("):
        return False
    before = tokens[parent - 1]
    if before.kind != IDENT or before.text in _JAVA_NOT_METHODS | _JAVA_NOT_TYPES:
        return False
    after = closes[parent] + 1
    return after < len(tokens) and not tokens[after].is_punct("->")


def _ts_type_braces(tokens: Sequence[Token]) -> frozenset[int]:
    """The ``{`` of each TypeScript class, interface, namespace or enum body."""
    found: set[int] = set()
    for index, token in enumerate(tokens):
        if token.kind != IDENT or token.text not in _TS_TYPES:
            continue
        if index > 0 and tokens[index - 1].is_punct("."):
            continue
        for position in range(index + 1, min(index + _TS_HEADER, len(tokens))):
            ahead = tokens[position]
            if ahead.is_punct("{"):
                found.add(position)
                break
            if ahead.is_punct(";", "=", "=>", "}", ")"):
                break
    return frozenset(found)


def _parameter_list(tokens: Sequence[Token], position: int) -> int | None:
    """The ``(`` of the parameters after ``fun``/``func``/``function`` at ``position - 1``."""
    limit = min(position + _MAX_LAMBDA, len(tokens))
    depth = 0
    while position < limit:
        token = tokens[position]
        if token.is_punct("<"):
            depth += 1
        elif token.is_punct(">"):
            depth -= 1
        elif token.is_punct("(") and depth <= 0:
            return position
        elif token.kind == PUNCT and token.text not in (".", ",", "?", "*"):
            return None
        position += 1
    return None


def _parameter_names(
    tokens: Sequence[Token], closes: Sequence[int], first: int, last: int
) -> list[int]:
    """The name in each comma-separated parameter between ``first`` and ``last``.

    The last name before the parameter's ``:`` or ``=`` (Swift's argument
    label and Java's type come before it), or each name a destructuring there
    binds (see ``_pattern_names``). A default value and a type are not read.
    """
    return _pattern_names(tokens, closes, first, min(last, len(tokens)), "(")


def _pattern_names(
    tokens: Sequence[Token], closes: Sequence[int], first: int, last: int, kind: str
) -> list[int]:
    """The names each comma-separated element between ``first`` and ``last`` binds.

    ``kind`` is the bracket the elements sit in. In a ``{`` (a TypeScript
    object pattern, a Swift enum case's labels) a ``:`` renames, so the name
    after it is bound (``{ key: name }``); elsewhere a type follows it. What
    follows an element's ``=`` is its default value, which binds nothing; an
    element that starts with a bracket is a nested destructuring.
    """
    names: list[int] = []
    position = first
    while position < last:
        end = position
        while end < last and not tokens[end].is_punct(","):
            if tokens[end].kind == PUNCT and tokens[end].text in _OPENERS:
                end = closes[end]
            end += 1
        end = min(end, last)
        names.extend(_element_names(tokens, closes, position, end, kind))
        position = end + 1
    return names


def _element_names(
    tokens: Sequence[Token], closes: Sequence[int], first: int, last: int, kind: str
) -> list[int]:
    """The names one element of a parameter list or a destructuring binds."""
    colon = -1
    position = first
    while position < last:
        token = tokens[position]
        if token.kind == PUNCT and token.text in _OPENERS:
            position = closes[position] + 1
            continue
        if token.is_punct("="):
            last = position
            break
        if token.is_punct(":") and colon < 0:
            colon = position
        position += 1
    if colon >= 0:
        first, last = (colon + 1, last) if kind == "{" else (first, colon)
    while first < last and tokens[first].is_punct("..."):
        first += 1
    if first < last and tokens[first].kind == PUNCT and tokens[first].text in _OPENERS:
        close = min(closes[first], last)
        return _pattern_names(tokens, closes, first + 1, close, tokens[first].text)
    candidate = -1
    position = first
    while position < last:
        token = tokens[position]
        if token.kind == PUNCT and token.text in _OPENERS:
            position = closes[position] + 1
            continue
        if token.kind == IDENT:
            candidate = position
        position += 1
    return [candidate] if candidate >= 0 else []


_Bind = Callable[..., None]


def _swift_pattern(
    tokens: Sequence[Token],
    closes: Sequence[int],
    index: int,
    bind_all: _Bind,
    *,
    start: int | None,
    end: int | None,
) -> None:
    """``case let .some(name)``: each name in the enum case's pattern."""
    following = tokens[index + 1]
    position = index + (2 if following.is_punct(".") else 1)
    while position < len(tokens) and tokens[position].kind == IDENT:
        position += 1
        if position < len(tokens) and tokens[position].is_punct("."):
            position += 1
        else:
            break
    if index + 1 < position < len(tokens) and tokens[position].is_punct("("):
        # `.point(x: a)` binds `a`
        bind_all(position + 1, closes[position], kind="{", start=start, end=end)


def _arrow(
    tokens: Sequence[Token],
    closes: Sequence[int],
    index: int,
    bind: _Bind,
    bind_parameters: _Bind,
) -> None:
    """A TypeScript arrow's parameters: ``a =>``, ``(a, b) =>``, ``(a): T =>``."""
    before = index - 1
    if before < 0:
        return
    token = tokens[before]
    if token.kind == IDENT and (before == 0 or not tokens[before - 1].is_punct(":", ".")):
        bind(before, start=index, expression=True)
        return
    # Back to the parameter list's `)`, past a return type.
    for position in range(before, max(-1, before - _MAX_LAMBDA), -1):
        ahead = tokens[position]
        if ahead.is_punct(")") and (position == before or tokens[position + 1].is_punct(":")):
            opening = _opening(closes, position)
            if opening is not None:
                bind_parameters(opening + 1, position, start=index, expression=True)
            return
        if ahead.is_punct(";", "{", "}", "=", "=>"):
            return


def _lambda(
    tokens: Sequence[Token],
    closes: Sequence[int],
    parents: Sequence[int],
    index: int,
    language: str,
    bind: _Bind,
    bind_parameters: _Bind,
) -> None:
    """A Kotlin lambda's ``{ a, b ->`` or a Java lambda's ``(a, b) ->`` / ``a ->``."""
    if language == "java":
        before = index - 1
        if before < 0:
            return
        token = tokens[before]
        if token.is_punct(")"):
            opening = _opening(closes, before)
            if opening is not None:
                bind_parameters(opening + 1, before, start=index, expression=True)
        elif token.kind == IDENT:
            back = before - 1
            while back >= 1 and tokens[back].is_punct(",") and tokens[back - 1].kind == IDENT:
                back -= 2
            if back < 0 or not tokens[back].is_ident("case", "default"):
                bind(before, start=index, expression=True)
        return
    brace = parents[index]
    if brace < 0 or not tokens[brace].is_punct("{") or index - brace > _MAX_LAMBDA:
        return
    for position in range(brace + 1, index):
        token = tokens[position]
        if token.kind != IDENT and not token.is_punct(*_LAMBDA_PUNCT):
            return
    if _when_body(tokens, closes, brace):
        return
    bind_parameters(brace + 1, index)


def _when_body(tokens: Sequence[Token], closes: Sequence[int], brace: int) -> bool:
    """Whether the ``{`` at ``brace`` opens a Kotlin ``when``'s entries."""
    before = brace - 1
    if before < 0:
        return False
    if tokens[before].is_ident("when"):
        return True
    if tokens[before].is_punct(")"):
        opening = _opening(closes, before)
        return opening is not None and opening > 0 and tokens[opening - 1].is_ident("when")
    return False


def _loop_or_closure(
    tokens: Sequence[Token],
    closes: Sequence[int],
    index: int,
    language: str,
    bind_parameters: _Bind,
) -> None:
    """Kotlin's ``for (a in …)``, Swift's ``for a in …`` and closure ``{ a, b in``."""
    position = index - 1
    while position >= 0 and index - position <= _MAX_LAMBDA:
        token = tokens[position]
        if language == "kotlin" and token.is_punct("("):
            if position > 0 and tokens[position - 1].is_ident("for"):
                bind_parameters(position + 1, index, climb=True)
                return
        elif language == "swift" and token.is_ident("for"):
            body = _block_after(tokens, closes, index)
            if position + 1 < index and body is not None:
                bind_parameters(position + 1, index, start=body - 1)
            return
        elif language == "swift" and token.is_punct("{"):
            if position + 1 < index:
                bind_parameters(position + 1, index)
            return
        if token.kind != IDENT and not token.is_punct(*_LAMBDA_PUNCT):
            return
        position -= 1


def _swift_scope(
    tokens: Sequence[Token], closes: Sequence[int], parents: Sequence[int], index: int
) -> tuple[int | None, int | None]:
    """``(start, end)`` of what the Swift ``let``/``var`` at ``index`` binds; None: the default.

    In a condition of an ``if``, ``while``, ``for`` or ``catch`` (``if let``,
    ``if case let``, ``case .a(let x)``) the names are in reach in that
    statement's body only; in a ``switch``'s ``case`` up to the next
    ``case`` or ``default``. A ``guard let`` and a plain local reach to the
    end of the block that holds them (the default).
    """
    case = -1
    position = index - 1
    while position >= 0:
        token = tokens[position]
        if token.kind == PUNCT:
            if token.text in ("{", "}", ";"):
                break
            if token.text in (")", "]"):
                opening = _opening(closes, position)
                if opening is None:
                    break
                position = opening
        elif token.is_ident("case"):
            case = position
        elif token.is_ident("if", "while", "for", "catch"):
            if token.text == "while" and position > 0 and tokens[position - 1].is_punct("}"):
                break  # a `repeat { … } while …`
            body = _block_after(tokens, closes, position)
            return (None, None) if body is None else (body - 1, len(tokens))
        elif token.is_ident("guard"):
            break
        position -= 1
    if case < 0 or parents[case] < 0:
        return None, None
    block = parents[case]
    for ahead in range(index + 1, min(closes[block], len(tokens))):
        if parents[ahead] == block and tokens[ahead].is_ident("case", "default"):
            return None, ahead
    return None, None


def _block_after(tokens: Sequence[Token], closes: Sequence[int], position: int) -> int | None:
    """The first ``{`` after ``position`` outside brackets: a statement's body, if any."""
    position += 1
    while position < len(tokens):
        token = tokens[position]
        if token.is_punct("{"):
            return position
        if token.kind == PUNCT and token.text in ("(", "["):
            position = closes[position] + 1
            continue
        if token.kind == PUNCT and token.text in (";", *_CLOSERS):
            return None
        position += 1
    return None


def _opening(closes: Sequence[int], close: int) -> int | None:
    """The index of the bracket that ``close`` closes."""
    for position in range(close - 1, -1, -1):
        if closes[position] == close:
            return position
    return None
