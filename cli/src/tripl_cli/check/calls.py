"""Call sites out of a token stream: ``callee(args…)`` and Objective-C ``[recv sel:arg …]``.

Language-aware only where the languages disagree:

* a labelled argument is ``label: value`` in Swift and ``label = value`` in
  Kotlin; TypeScript and Java have none (an object literal is a value, and
  ``object_arg`` in the config reads its keys as labels instead);
* a message send exists only in Objective-C;
* ``->`` ends a signature only in Swift (``func f() -> T``); in Kotlin it opens a
  ``when`` branch or a lambda body and in Java a lambda body, so the call after
  it is scanned.

A call may span any number of lines — the tokens carry no newlines, and the
argument list is cut at its balanced closing parenthesis. Builder chains that
follow the call (``Structured(…).label("x").value(3)``) are collected as
``Call.chain`` so a preset can read them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from tripl_cli.check.implicit_init import generic_parameters, implied_init_type
from tripl_cli.check.lexer import IDENT, NUMBER, PUNCT, STRING, Token

# Reserved words that read as `name(` but open a statement or an expression:
# `if (a) track(1)` has one call, not two. Only words no language here lets
# a function take, so `of(1, 2)` (RxJS) or `with(a)` stay calls, and only
# when no `.` precedes them: `.for(a)` is a Swift implicit member.
_KEYWORD_CALLEES: dict[str, frozenset[str]] = {
    language: frozenset({"if", "while", "for", "switch", "catch", "return", "throw"} | extra)
    for language, extra in {
        "ts": {"typeof"},
        "kotlin": {"when"},
        "swift": {"guard"},
        "java": {"synchronized"},
        "objc": {"synchronized"},
    }.items()
}

# An identifier directly before a callee means a declaration (`func log(`,
# `void log(`, `fun log(`), except for these, which precede EXPRESSIONS.
_EXPRESSION_KEYWORDS = frozenset(
    {
        "return",
        "await",
        "try",
        "new",
        "throw",
        "in",
        "else",
        "case",
        "yield",
        "typeof",
        "void",
        "do",
        "then",
        "is",
        "as",
        "not",
        "and",
        "or",
        "of",
        "when",
        "if",
        "while",
        "guard",
        "defer",
        "go",
        "echo",
        "default",
        "export",
        "async",
    }
)

# Swift words that can stand before an implicit member `.name(…)` and are no
# receiver of it; after the pattern ones the member is matched, not called.
_SWIFT_PATTERN_KEYWORDS = frozenset({"case", "let", "var"})
_SWIFT_KEYWORDS = _EXPRESSION_KEYWORDS | _SWIFT_PATTERN_KEYWORDS
# What ends a walk back through a Swift `case` list's items to its `case`.
_SWIFT_CASE_STOPS = frozenset({"{", "}", ";", "(", "[", "=", ":", "->"})

# Kotlin labelled jumps:`return@forEach log(…)` is a call, not a declaration.
_LABELLED_JUMPS = frozenset({"return", "break", "continue"})

# What ends the expression a ternary branch's call sits in, walking back to its `?`:
# `cond ? on && track(…) : …` is a branch, `foo(): string {` after `;` or `}` is not.
_TERNARY_STOPS = frozenset({";", ",", "{", "}", ":", "=", "=>", "[", "("})

_OPENERS = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = {")": "(", "]": "[", "}": "{"}

# Longest builder chain read after a call; past this it is a fluent API, not a
# tracking call, and nothing more is learned from it.
_MAX_CHAIN = 12
# Explicit type arguments before a call's parentheses (`track<Props>(…)`):
# the languages that write them there, the punctuation a type there may hold
# besides nested `<…>` and bracketed groups, and how many tokens are read
# before the `<` is taken for a comparison.
_TYPE_ARGUMENT_LANGUAGES = frozenset({"ts", "kotlin"})
_TYPE_ARGUMENT_PUNCT = {"ts": (".", ",", "|", "&", "=>", "..."), "kotlin": (".", ",", "?", "*")}
_TYPE_ARGUMENTS_MAX = 64


@dataclass(frozen=True, slots=True)
class Arg:
    """One argument: its label (if any), its position, and its value tokens."""

    label: str | None
    index: int
    tokens: tuple[Token, ...]


@dataclass(frozen=True, slots=True)
class ChainCall:
    method: str
    args: tuple[Arg, ...]
    # Where the link's argument list ends. Outside equality: it adds nothing
    # `args` does not say, and only `tripl check --list` reads it.
    end: int = field(compare=False)


@dataclass(frozen=True, slots=True)
class Call:
    """A function call, or an Objective-C message send.

    For a message ``selector`` is set and ``callee`` is the receiver; for a
    function call ``selector`` is None. ``end`` is where the call's own
    argument list ends; each link of its ``chain`` says where its own does.
    ``implied_type`` is the type a Swift implicit ``.init(…)`` builds when the
    declaration it initialises names it (``let v: ScreenView = .init(…)``),
    else None; ``callee`` stays ``init``, as written.
    """

    callee: str
    args: tuple[Arg, ...]
    offset: int
    end: int
    selector: str | None = None
    chain: tuple[ChainCall, ...] = ()
    implied_type: str | None = None


def matching(tokens: list[Token], open_index: int) -> int:
    """Index of the token closing the group opened at ``open_index``, or ``len(tokens)``."""
    depth = 0
    for index in range(open_index, len(tokens)):
        token = tokens[index]
        if token.kind != PUNCT:
            continue
        if token.text in _OPENERS:
            depth += 1
        elif token.text in _CLOSERS:
            depth -= 1
            if depth == 0:
                return index
    return len(tokens)


def closers(tokens: list[Token]) -> list[int]:
    """Per token index: what ``matching`` returns for the bracket that opens there.

    One pass over ``tokens`` instead of one scan per bracket, for a reader that
    asks about many nested brackets: asking ``matching`` at every level of
    ``f(f(f(…)))`` reads the rest of the nest again each time. As ``matching``
    does, it counts brackets without checking their kind, so a mismatched pair
    (``( ]``) still closes, a closer with nothing open is passed over, and a
    bracket that never closes gets ``len(tokens)``. The value at a token that
    opens nothing is ``len(tokens)`` too, and means nothing.
    """
    table = [len(tokens)] * len(tokens)
    open_at: list[int] = []
    for index, token in enumerate(tokens):
        if token.kind != PUNCT:
            continue
        if token.text in _OPENERS:
            open_at.append(index)
        elif token.text in _CLOSERS and open_at:
            table[open_at.pop()] = index
    return table


def _openers(tokens: list[Token], closes: Sequence[int]) -> list[int]:
    """Per token index: where the bracket that closes there opens, else -1.

    ``closes`` is ``closers(tokens)``, read backwards: the bracket a closer is
    paired with there is the one counting brackets back from it would reach.
    """
    table = [-1] * len(tokens)
    for index, close in enumerate(closes):
        if close < len(tokens):
            table[close] = index
    return table


def split_top_level(
    tokens: list[Token] | tuple[Token, ...], separator: str = ","
) -> list[list[Token]]:
    """``tokens`` split at ``separator`` wherever it is not inside (), [] or {}."""
    parts: list[list[Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.kind == PUNCT:
            if token.text in _OPENERS:
                depth += 1
            elif token.text in _CLOSERS:
                depth -= 1
            elif token.text == separator and depth == 0:
                parts.append([])
                continue
        parts[-1].append(token)
    if parts == [[]]:
        return []
    return parts


def _parts(
    tokens: list[Token], start: int, stop: int, closes: Sequence[int]
) -> list[tuple[int, int]]:
    """Where the parts of ``split_top_level(tokens[start:stop])`` start and stop.

    For a range no bracket in it closes before it opens, such as what a group's
    brackets hold. Each bracketed group is stepped over through ``closes``
    (``closers(tokens)``) rather than read, so a call nested in an argument is
    not read again for each call around it.
    """
    if start >= stop:
        return []
    bounds: list[tuple[int, int]] = []
    first = position = start
    while position < stop:
        token = tokens[position]
        if token.kind == PUNCT:
            if token.text in _OPENERS:
                position = closes[position] + 1
                continue
            if token.text == ",":
                bounds.append((first, position))
                first = position + 1
        position += 1
    bounds.append((first, stop))
    return bounds


def _args(
    tokens: list[Token], open_index: int, close_index: int, language: str, closes: Sequence[int]
) -> tuple[Arg, ...]:
    args: list[Arg] = []
    for index, (start, stop) in enumerate(_parts(tokens, open_index + 1, close_index, closes)):
        label: str | None = None
        if (
            stop - start >= 2
            and tokens[start].kind == IDENT
            and (
                (language == "swift" and tokens[start + 1].is_punct(":"))
                or (language == "kotlin" and tokens[start + 1].is_punct("="))
            )
        ):
            label, start = tokens[start].text, start + 2
        args.append(Arg(label, index, tuple(tokens[start:stop])))
    return tuple(args)


def _is_labelled_jump(tokens: list[Token], label_index: int) -> bool:
    """``tokens[label_index]`` is the label of ``return@label`` / ``break@label``."""
    return (
        label_index >= 2
        and tokens[label_index - 1].is_punct("@")
        and tokens[label_index - 2].kind == IDENT
        and tokens[label_index - 2].text in _LABELLED_JUMPS
    )


def _in_ternary(tokens: list[Token], opens: Sequence[int], first: int) -> bool:
    """The call starting at ``tokens[first]`` is in a ternary branch (``? … call(…) :``).

    Walks back over the expression the call is part of, stepping over whole
    bracket groups, so an operand before the call keeps it a branch:
    ``ok ? on && track(…) : x``, ``ok ? "x" + track(…) : x``. The walk stops at
    what ends an expression or a member (``;``, ``,``, ``{``, ``}``, ``:``, ``=``,
    an opening bracket); a method definition ``name(params): Type {`` has
    nothing but modifiers between it and the previous member.
    """
    index = first - 1
    while index >= 0:
        token = tokens[index]
        if token.is_punct("?"):
            return True
        if token.is_punct(")", "]") and opens[index] >= 0:
            index = opens[index] - 1
            continue
        if token.kind == PUNCT and token.text in _TERNARY_STOPS:
            return False
        index -= 1
    return False


def _swift_case_item(tokens: list[Token], opens: Sequence[int], first: int) -> bool:
    """``tokens[first]`` starts an item of a Swift ``case`` list, not a call.

    ``case event(String)`` and the ``other(Int)`` of ``case a(String), other(Int)``
    declare enum cases; ``.b(let x)`` in ``case .a(let x), .b(let x):`` is a
    pattern. Walks back over the list's earlier items to its ``case``.
    """
    index = first - 1
    if index >= 0 and tokens[index].is_punct("."):
        index -= 1
    if index >= 0 and tokens[index].kind == IDENT and tokens[index].text in ("let", "var"):
        index -= 1
    if index < 0:
        return False
    if tokens[index].kind == IDENT:
        return tokens[index].text == "case"
    if not tokens[index].is_punct(","):
        return False
    while index >= 0:
        token = tokens[index]
        if token.is_punct(")", "]") and opens[index] >= 0:
            index = opens[index] - 1
            continue
        if token.kind == IDENT and token.text == "case":
            return True
        if token.kind == PUNCT and token.text in _SWIFT_CASE_STOPS:
            return False
        index -= 1
    return False


def _callee(
    tokens: list[Token], opens: Sequence[int], name_index: int, source: str, language: str
) -> tuple[str, int] | None:
    """The dotted chain ending at ``tokens[name_index]``, normalised, and its first index.

    ``None`` when the identifier is being DECLARED rather than called. Optional
    chaining (``?.``, ``?``, ``!``) is dropped, and a call or subscript inside
    the chain reads as ``()`` / ``[]`` whatever it held, so
    ``Analytics.shared()?.log`` normalises to ``Analytics.shared().log``.
    ``opens`` is ``_openers(tokens, closers(tokens))``.
    """
    pieces = [tokens[name_index].text]
    index = name_index
    while index >= 2:
        dot = tokens[index - 1]
        if not dot.is_punct(".", "?.", "::"):
            break
        before = index - 2
        while before >= 0 and tokens[before].is_punct("?", "!"):
            before -= 1
        if before < 0:
            break
        token = tokens[before]
        if (
            language == "swift"
            and token.kind == IDENT
            and token.text in _SWIFT_KEYWORDS
            and not (before >= 1 and tokens[before - 1].is_punct(".", "?."))
        ):
            # A keyword is no receiver: `return .event(…)` calls the implicit
            # member, and `case .event(let n)` / `case let .event(n)` is a pattern.
            if token.text in _SWIFT_PATTERN_KEYWORDS:
                return None
            break
        if token.kind == IDENT:
            pieces.append(".")
            pieces.append(token.text)
            index = before
            continue
        if token.is_punct(")", "]"):
            open_index = opens[before]
            if open_index <= 0 or tokens[open_index - 1].kind != IDENT:
                break
            pieces.append(".")
            pieces.append("()" if token.text == ")" else "[]")
            pieces.append(tokens[open_index - 1].text)
            index = open_index - 1
            continue
        break
    if index >= 1:
        previous = tokens[index - 1]
        # Only on the SAME line: Swift and Kotlin end statements at a newline,
        # so `x = y` followed by `log(…)` on the next line is a call.
        same_line = "\n" not in source[previous.end : tokens[index].offset]
        # Swift `case event(String)` declares an enum case; `case` before a call
        # only reads as an expression keyword in the other languages.
        if language == "swift" and _swift_case_item(tokens, opens, index):
            return None
        if (
            same_line
            and previous.kind == IDENT
            and previous.text not in _EXPRESSION_KEYWORDS
            and not _is_labelled_jump(tokens, index - 1)
        ):
            return None
        # `->` marks a declaration only in Swift (a return type or a closure
        # signature). In Kotlin it opens a `when` branch or a lambda body and in
        # Java a lambda body, and the call after it is a real call.
        if language == "swift" and previous.is_punct("->"):
            return None
    return "".join(reversed(pieces)), index


def _chain(
    tokens: list[Token], after: int, language: str, closes: Sequence[int]
) -> tuple[tuple[ChainCall, ...], int]:
    chain: list[ChainCall] = []
    index = after
    while len(chain) < _MAX_CHAIN:
        probe = index
        while probe < len(tokens) and tokens[probe].is_punct("?", "!"):
            probe += 1
        if not (
            probe + 2 < len(tokens)
            and tokens[probe].is_punct(".", "?.")
            and tokens[probe + 1].kind == IDENT
            and tokens[probe + 2].is_punct("(")
        ):
            break
        close = closes[probe + 2]
        args = _args(tokens, probe + 2, close, language, closes)
        end = tokens[min(close, len(tokens) - 1)].end
        chain.append(ChainCall(tokens[probe + 1].text, args, end))
        index = close + 1
    return tuple(chain), index


def _after_type_arguments(
    tokens: list[Token], less: int, language: str, closes: Sequence[int]
) -> int | None:
    """The index after the ``<…>`` opening at ``tokens[less]``, if it reads as type arguments.

    Only types may stand inside (names, dots, commas, the language's type
    operators, literal types, bracketed groups stepped over whole), so a
    comparison (``a < b && c > (d)``) is not taken for one. ``None`` otherwise.
    """
    allowed = _TYPE_ARGUMENT_PUNCT[language]
    depth = 0
    index = less
    stop = min(len(tokens), less + _TYPE_ARGUMENTS_MAX)
    while index < stop:
        token = tokens[index]
        if token.is_punct("<"):
            depth += 1
        elif token.is_punct(">"):
            depth -= 1
            if depth == 0:
                return index + 1
        elif token.kind == PUNCT and token.text in _OPENERS:
            index = closes[index]
            if index >= len(tokens):
                return None
        elif not (token.kind in (IDENT, STRING, NUMBER) or token.is_punct(*allowed)):
            return None
        index += 1
    return None


def _argument_list(
    tokens: list[Token], index: int, language: str, closes: Sequence[int]
) -> int | None:
    """Where the argument list of a call named at ``tokens[index]`` opens, if it is one.

    Right after the name, or after explicit type arguments in TypeScript and
    Kotlin (``logEvent<Props>(…)``). An optional call opens it too: TypeScript
    ``logEvent?.(…)`` and Swift ``track?(…)``, whose ``?`` touches the name and
    the parenthesis (a Swift ternary's ``?`` has a space before it).
    """
    following = index + 1
    if (
        language in _TYPE_ARGUMENT_LANGUAGES
        and following < len(tokens)
        and tokens[following].is_punct("<")
    ):
        after = _after_type_arguments(tokens, following, language, closes)
        if after is None:
            return None
        following = after
    if following + 1 < len(tokens) and tokens[following + 1].is_punct("("):
        mark = tokens[following]
        if (language == "ts" and mark.is_punct("?.")) or (
            language == "swift"
            and mark.is_punct("?")
            and tokens[following - 1].end == mark.offset
            and mark.end == tokens[following + 1].offset
        ):
            following += 1
    if following < len(tokens) and tokens[following].is_punct("("):
        return following
    return None


def find_calls(tokens: list[Token], language: str, source: str) -> list[Call]:
    """Every function call in ``tokens``, plus every message send when ``language`` is objc.

    ``source`` is the text ``tokens`` came from; it is consulted for line breaks
    only, which is how a declaration (``void log(…)``, ``func log(…)``) is told
    from a call on the next line after a statement with no semicolon.

    Where each bracket closes is found once (``closers``) and looked up from
    there, and an argument list is split at its top level only, so finding
    calls nested in each other's arguments reads about the file's size, not
    the square of how deeply they nest. What is handed out still grows with the
    nesting: each argument holds a copy of its tokens, the calls inside it
    included.
    """
    calls: list[Call] = []
    generics = generic_parameters(tokens) if language == "swift" else frozenset()
    closes = closers(tokens)
    opens = _openers(tokens, closes)
    for index in range(len(tokens) - 1):
        token = tokens[index]
        if token.kind != IDENT:
            continue
        opening = _argument_list(tokens, index, language, closes)
        if opening is None:
            continue
        found = _callee(tokens, opens, index, source, language)
        if found is None:
            continue
        callee, first = found
        if callee in _KEYWORD_CALLEES.get(language, frozenset()) and not (
            index > 0 and tokens[index - 1].is_punct(".")
        ):
            continue
        close = closes[opening]
        if language in ("ts", "java", "objc") and close + 1 < len(tokens):
            # `name(params) {` / `name(params): Type {` is a method DEFINITION in
            # these languages; Swift and Kotlin use that shape for a trailing closure.
            # A `:` after a call that is the middle of a ternary is not a return type.
            following = tokens[close + 1]
            in_ternary = _in_ternary(tokens, opens, first)
            if following.is_punct("{") or (
                language == "ts" and following.is_punct(":") and not in_ternary
            ):
                continue
        args = _args(tokens, opening, close, language, closes)
        chain, _ = _chain(tokens, close + 1, language, closes)
        end = tokens[min(close, len(tokens) - 1)].end
        implied = implied_init_type(tokens, index, generics) if language == "swift" else None
        calls.append(
            Call(callee, args, tokens[first].offset, end, chain=chain, implied_type=implied)
        )
    if language == "objc":
        calls.extend(_messages(tokens, closes))
    calls.sort(key=lambda call: call.offset)
    return calls


def _messages(tokens: list[Token], closes: Sequence[int]) -> list[Call]:
    """``[receiver part1:arg1 part2:arg2]`` sends; unary sends and subscripts are skipped.

    Only the top level of each send's brackets is read, the groups in it
    stepped over through ``closes`` (``closers(tokens)``).
    """
    found: list[Call] = []
    texts = [token.text for token in tokens]
    for index, token in enumerate(tokens):
        if not token.is_punct("["):
            continue
        if index > 0 and tokens[index - 1].is_punct("@"):
            continue  # @[ … ] is an array literal
        close = closes[index]
        first = index + 1
        parts: list[tuple[str, int]] = []
        # The ternaries open at the send's top level: their `:` is no part's.
        # `log:isNew ? kA : kB` holds one part, `kA :` being a branch.
        ternaries = 0
        position = first
        while position < close:
            item = tokens[position]
            if item.kind == PUNCT and item.text in _OPENERS:
                position = closes[position] + 1
                continue
            if item.is_punct("?"):
                ternaries += 1
            elif item.is_punct(":") and ternaries:
                ternaries -= 1
            elif (
                position > first
                and item.kind == IDENT
                and position + 1 < close
                and tokens[position + 1].is_punct(":")
                and not tokens[position - 1].is_punct(".", "->")
            ):
                if ternaries:
                    ternaries -= 1
                    position += 2
                    continue
                parts.append((item.text, position))
            position += 1
        if not parts:
            continue
        receiver = " ".join(texts[first : parts[0][1]]).replace("[ ", "[").replace(" ]", "]")
        args: list[Arg] = []
        for number, (name, position) in enumerate(parts):
            stop = parts[number + 1][1] if number + 1 < len(parts) else close
            # Variadic tails (`arrayWithObjects:a, b, nil`) keep only the first value.
            head = _parts(tokens, position + 2, stop, closes)
            args.append(Arg(name, number, tuple(tokens[head[0][0] : head[0][1]]) if head else ()))
        selector = "".join(f"{name}:" for name, _ in parts)
        end = tokens[min(close, len(tokens) - 1)].end
        found.append(Call(receiver, tuple(args), token.offset, end, selector=selector))
    return found
