"""Static mode: source files -> tracking call sites -> validation items.

Two passes over the tree. The first tokenizes every configured enum file and
every source file and builds one ``SymbolIndex``, because the enum a call's
``.home`` refers to is usually declared in a different file — often one outside
``sources``. The second finds the call sites, matches each against the event
types IN CONFIG ORDER (the first matching spec wins, so a call is never counted
as two event types), and maps its arguments onto plan fields. It also reads
each file's ``tripl-check-ignore`` markers (``suppress.py``) and hands every
item the ones covering its call.

``first_pass`` and ``second_pass`` are public because ``inventory`` (what
``tripl check --list`` shows) runs the very same passes rather than a copy of
them; nothing it learns flows back into ``scan()``. So does ``base_items``,
the gate's scan of the tree as it was before a change (``gate.py``): the same
passes and the same config over a ``Snapshot``, which hands the first pass
each changed file's base text instead of the file on disk.

Nothing here touches the network.
"""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from tripl_cli.check.cache import ScanCache, text_digest
from tripl_cli.check.calls import Arg, Call, find_calls
from tripl_cli.check.compose import Placeholder, Template, composed, linked
from tripl_cli.check.config import (
    FIELD_PREFIX,
    NAME,
    NAME_IGLU,
    PROPERTIES,
    RESERVED_TARGETS,
    VALUE_NUMBER,
    CallSpec,
    CheckConfig,
    EnumSource,
    EventTypeSpec,
    field_target,
)
from tripl_cli.check.lexer import EXTENSIONS, LineIndex, Token, tokenize
from tripl_cli.check.lint import lint_items
from tripl_cli.check.model import (
    SKIP_TOO_LARGE,
    SKIP_UNREADABLE,
    CheckItem,
    ConstantUse,
    Marker,
    Origin,
    SkippedFile,
    Suppression,
)
from tripl_cli.check.places import FilePlaces
from tripl_cli.check.suppress import KEYWORD, attach, markers
from tripl_cli.check.symbols import SymbolIndex
from tripl_cli.check.values import Evaluator, Value
from tripl_cli.check.values import text as literal_text
from tripl_cli.errors import TriplConfigError

# Past this a file is generated or bundled, not written by hand.
MAX_FILE_BYTES = 2_000_000
# One call site may expand into this many items (a name function returning
# several strings, times a field doing the same); past it the rest is dynamic.
MAX_EXPANSION = 50

_IGLU = re.compile(r"iglu:[^/]+/([^/]+)/[^/]+/[^/]+")

# Where a value the call spec gives itself comes from: its `set` (one fixed
# string), or its `compose` (a template over several arguments).
SPEC_SET = "set"
SPEC_COMPOSE = "compose"

# Why a ``Snapshot`` has no text for a file: it did not exist at the base.
SKIP_ABSENT = "absent"

# How the first pass reads a file: ``(text, None)``, or ``(None, why)``.
Read = Callable[[Path], tuple[str | None, str | None]]


@dataclass(frozen=True)
class SourceFile:
    path: Path
    relative: str
    language: str


@dataclass(frozen=True)
class ScanOutcome:
    items: tuple[CheckItem, ...]
    files: int
    calls: int
    # Configured files the scan did not read, so a report can say it checked less.
    skipped: tuple[SkippedFile, ...] = ()
    # Every ``tripl-check-ignore`` marker in the scanned files, valid or not.
    markers: tuple[Marker, ...] = ()


# --- globbing -------------------------------------------------------------------
@lru_cache(maxsize=256)
def glob_regex(pattern: str) -> re.Pattern[str]:
    """A ``**``-aware glob over POSIX relative paths. ``{a,b}`` alternation is supported.

    Each alternative is a glob of its own: ``{web/**,lib/**}`` and
    ``**/{*.test,*.spec}.ts`` match as the two patterns they stand for.
    """
    text = pattern.strip()
    if text.startswith("./"):
        text = text[2:]
    return re.compile(_glob_body(text))


def _glob_body(text: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if text.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif text.startswith("**", index):
            out.append(".*")
            index += 2
        elif char == "*":
            out.append("[^/]*")
            index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "{":
            options, end = _brace_options(text, index)
            if end < 0:
                out.append(re.escape(char))
                index += 1
            else:
                out.append("(?:" + "|".join(_glob_body(option) for option in options) + ")")
                index = end + 1
        else:
            out.append(re.escape(char))
            index += 1
    return "".join(out)


def _brace_options(text: str, start: int) -> tuple[list[str], int]:
    """The comma-separated options of the ``{…}`` at ``start`` and its ``}``; -1 if unclosed."""
    options: list[str] = []
    depth = 0
    last = start + 1
    for index in range(start + 1, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            if depth == 0:
                options.append(text[last:index])
                return options, index
            depth -= 1
        elif char == "," and depth == 0:
            options.append(text[last:index])
            last = index + 1
    return [], -1


def _matches(relative: str, patterns: Iterable[str]) -> bool:
    return any(glob_regex(pattern).fullmatch(relative) for pattern in patterns)


def _is_dir_pattern_match(relative_dir: str, patterns: Iterable[str]) -> bool:
    """Whether everything under ``relative_dir`` is excluded, so the walk can prune it."""
    probe = f"{relative_dir}/\0probe"
    return any(glob_regex(pattern).fullmatch(probe) for pattern in patterns)


def excluded(relative: str, exclude: Iterable[str]) -> bool:
    """Whether ``walk`` leaves ``relative`` out: matched itself, or under a pruned directory.

    The one rule for what ``exclude:`` takes away. The walk prunes a
    directory everything under which an exclude matches (``Sources/Vendor/*``
    prunes ``Sources/Vendor/Lib/K.swift`` too, which the pattern itself does
    not match), so a path is tested against every directory above it as well.
    """
    exclude = tuple(exclude)
    if _matches(relative, exclude):
        return True
    parts = relative.split("/")
    return any(
        _is_dir_pattern_match("/".join(parts[:depth]), exclude) for depth in range(1, len(parts))
    )


def _directories(root: Path, exclude: tuple[str, ...]) -> Iterator[tuple[str, str, list[str]]]:
    """``(directory, posix-relative directory, sorted file names)`` of every directory kept.

    In walk order, the excluded ones pruned with all they hold.
    """
    top = os.fspath(root)
    relative_of = {top: ""}
    for directory, subdirs, files in os.walk(top):
        relative_dir = relative_of.pop(directory)
        kept = sorted(
            name
            for name in subdirs
            if not _is_dir_pattern_match(f"{relative_dir}/{name}".lstrip("/"), exclude)
        )
        subdirs[:] = kept
        for name in kept:
            relative_of[os.path.join(directory, name)] = (
                f"{relative_dir}/{name}" if relative_dir else name
            )
        yield directory, relative_dir, sorted(files)


def walk(
    root: Path,
    include: Iterable[str],
    exclude: Iterable[str],
    *,
    cache: ScanCache | None = None,
) -> Iterator[tuple[Path, str]]:
    """Every file under ``root`` matching ``include`` and not ``exclude``, sorted.

    Yields ``(path, posix-relative path)``; excluded directories are pruned,
    by the same rule ``excluded`` states for one path. With a ``cache`` the
    directories are listed once a run for every walk with this ``exclude``.
    """
    include = tuple(include)
    exclude = tuple(exclude)
    directories: Iterable[tuple[str, str, list[str]]]
    if cache is None:
        directories = _directories(root, exclude)
    else:
        listed = (os.fspath(root), exclude)
        if listed not in cache.listings:
            cache.listings[listed] = list(_directories(root, exclude))
        directories = cache.listings[listed]
    for directory, relative_dir, files in directories:
        base = Path(directory)
        for name in files:
            relative = f"{relative_dir}/{name}" if relative_dir else name
            if _matches(relative, include) and not _matches(relative, exclude):
                yield base / name, relative


def discover(
    config: CheckConfig, *, limit: int | None = None, cache: ScanCache | None = None
) -> list[SourceFile]:
    """The source files under ``config.root``, in walk order; the first ``limit`` when given.

    With a limit the walk stops there, so a huge tree is not walked to its end
    (and the ``cache`` is not used to list it).
    """
    if not config.root.is_dir():
        raise TriplConfigError(f"the check root {config.root} is not a directory.")
    found: list[SourceFile] = []
    listing = cache if limit is None else None
    for path, relative in walk(config.root, config.sources, config.exclude, cache=listing):
        language = EXTENSIONS.get(path.suffix.lower())
        if language is None:
            continue
        if limit is not None and len(found) >= limit:
            break
        found.append(SourceFile(path, relative, language))
    return found


def _read(path: Path) -> tuple[str | None, str | None]:
    """``(text, None)``, or ``(None, why)`` for a file the scan leaves out."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None, SKIP_TOO_LARGE
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError:
        return None, SKIP_UNREADABLE


# How the scan reads a file from disk, for a caller that reads ahead of it.
disk_read: Read = _read


def newlines(text: str) -> str:
    """``text`` with its line ends read as ``_read`` reads them (universal newlines)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def source_language(config: CheckConfig, relative: str) -> str | None:
    """The language the scan reads ``relative`` in as a source file, were it there; else None."""
    if not _matches(relative, config.sources) or excluded(relative, config.exclude):
        return None
    return EXTENSIONS.get(Path(relative).suffix.lower())


def enum_sources(config: CheckConfig, relative: str) -> list[EnumSource]:
    """The ``enums:`` entries that would read the file at ``relative``, were it there."""
    if excluded(relative, config.exclude):
        return []
    return [source for source in config.enums if _matches(relative, source.patterns)]


def scanned(config: CheckConfig, relative: str) -> bool:
    """Whether the scan reads the file at ``relative`` (to the check root), were it there.

    Its size aside: ``fits`` is the other half of the rule, for text in hand.
    """
    return source_language(config, relative) is not None or bool(enum_sources(config, relative))


def fits(text: str) -> bool:
    """Whether a file of ``text`` is within the size ``_read`` reads, counted in UTF-8 bytes.

    For a base text the gate rebuilt, whose bytes are not on disk. A byte the
    decoding replaced counts as three, so the count errs toward too large,
    which leaves the file out of the base: every call in it is then new.
    """
    return len(text.encode("utf-8", "surrogatepass")) <= MAX_FILE_BYTES


@dataclass(frozen=True)
class Snapshot:
    """The tree at the base of a change: the files it changed as they were, the rest as they are.

    ``texts`` maps a file's path (under the check root, as the walk names it)
    to its base text, or None for a file the base did not have. ``deleted``
    holds ``(path, relative)`` for each file the base had and the tree no
    longer does, which the walk cannot find.
    """

    texts: Mapping[Path, str | None] = field(default_factory=dict)
    deleted: tuple[tuple[Path, str], ...] = ()
    # Directories the base did not have as they are now (a submodule the
    # change moved): every file under one reads as absent.
    absent: tuple[Path, ...] = ()

    def read(self, path: Path) -> tuple[str | None, str | None]:
        if any(path.is_relative_to(directory) for directory in self.absent):
            return None, SKIP_ABSENT
        if path in self.texts:
            text = self.texts[path]
            if text is None:
                return None, SKIP_ABSENT
            # The base's own size, its line ends as they were, under the cap
            # the scan applies to it; then read as ``_read`` reads a file.
            return (newlines(text), None) if fits(text) else (None, SKIP_TOO_LARGE)
        return _read(path)


# --- the two passes -------------------------------------------------------------
class Parsed(NamedTuple):
    """One scanned source the first pass read.

    ``tokens`` are None when the pass had a cache, which tokenizes the file
    only when a pass needs its tokens (``digest`` is its text's, for that).
    """

    source: SourceFile
    text: str
    tokens: list[Token] | None
    digest: bytes = b""


@dataclass(frozen=True)
class Tree:
    """What the first pass read: the one symbol index, and every scanned source."""

    symbols: SymbolIndex
    parsed: tuple[Parsed, ...]
    # Configured files it could not read, sorted by path.
    skipped: tuple[SkippedFile, ...]
    cache: ScanCache | None = None
    # `cache.config_digest` of the event types: what a file's match flag is kept under.
    matching: bytes | None = None


@dataclass(frozen=True)
class FileCalls:
    """One scanned file in the second pass: every call in it, with what it matched.

    ``calls`` pairs each call ``find_calls`` found (in offset order) with the
    event type and call spec that matched it, or None. ``places`` is the
    file's own lookups by position, shared with ``evaluator``: its function
    scopes are built once, whoever asks first.
    """

    source: SourceFile
    text: str
    tokens: list[Token]
    lines: LineIndex
    evaluator: Evaluator
    calls: tuple[tuple[Call, tuple[EventTypeSpec, CallSpec] | None], ...]
    places: FilePlaces


def scan(config: CheckConfig, *, cache: ScanCache | None = None) -> ScanOutcome:
    """Find and map every configured tracking call under ``config.root``.

    ``cache`` (``cache.py``) skips the work earlier runs, or this one, did on
    a file with the same text; what is found is the same either way.
    """
    if not config.event_types:
        raise TriplConfigError(
            "the check config names no event types; add an `event_types:` section "
            "saying how each plan event type is tracked."
        )
    tree = first_pass(config, discover(config, cache=cache), cache=cache)
    items: list[CheckItem] = []
    found_markers: list[Marker] = []
    matched = 0
    for found in second_pass(config, tree, skip_quiet=True):
        hits = [(call, hit) for call, hit in found.calls if hit is not None]
        placed = markers(
            found.source.relative, found.text, found.tokens, found.source.language, found.lines
        )
        found_markers.extend(entry.marker for entry in placed)
        covering = attach(placed, [call for call, _ in hits], found.lines) if placed else {}
        for index, (call, (event_type, spec)) in enumerate(hits):
            matched += 1
            origin = call_origin(found.source, call, found.lines)
            # Called from here, not through a helper: every frame above the
            # evaluator is stack a deeply nested argument cannot use.
            collected = collect_call(call, spec, event_type, found.evaluator)
            items.extend(
                call_items(collected, event_type.name, origin, suppressions=covering.get(index, ()))
            )
    linted = tuple(lint_items(items, config.lint, field_keys=False))
    return ScanOutcome(linted, len(tree.parsed), matched, tree.skipped, tuple(found_markers))


def base_items(
    config: CheckConfig, snapshot: Snapshot, *, cache: ScanCache | None = None
) -> list[CheckItem]:
    """The items ``scan`` would find in the tree at the base: the same passes, the same config.

    The walk is of today's tree, which the snapshot corrects: a file added
    since reads as absent, a changed one as it was, and a deleted one is
    walked again if the config would read it. Markers are read on the base
    text as ``scan`` reads them, because which findings a call waives is part
    of what is compared (``gate.item_key``).
    """
    if not config.event_types:
        return []
    files = discover(config, cache=cache)
    enum_paths = list(enum_files(config, cache=cache))
    walked = {source.path for source in files} | {path for path, _, _ in enum_paths}
    for path, relative in snapshot.deleted:
        if path in walked:
            continue
        # The walk's own rule, so a file it would not have read stays out.
        language = source_language(config, relative)
        if language is not None:
            files.append(SourceFile(path, relative, language))
        for enum_source in enum_sources(config, relative):
            enum_paths.append((path, relative, _enum_languages(enum_source, path)))
    tree = first_pass(config, files, read=snapshot.read, enums=enum_paths, cache=cache)
    items: list[CheckItem] = []
    for found in second_pass(config, tree, skip_quiet=True):
        hits = [(call, hit) for call, hit in found.calls if hit is not None]
        placed = markers(
            found.source.relative, found.text, found.tokens, found.source.language, found.lines
        )
        covering = attach(placed, [call for call, _ in hits], found.lines) if placed else {}
        for index, (call, (event_type, spec)) in enumerate(hits):
            origin = call_origin(found.source, call, found.lines)
            # Called from here, as in scan(): no frame above the evaluator.
            collected = collect_call(call, spec, event_type, found.evaluator)
            items.extend(
                call_items(collected, event_type.name, origin, suppressions=covering.get(index, ()))
            )
    # Linted as scan() lints, so a finding the base had is not new, and one a
    # change brought in (a constant edited into a duplicate) changes the item.
    return lint_items(items, config.lint, field_keys=False)


def enum_files(
    config: CheckConfig, *, cache: ScanCache | None = None
) -> Iterator[tuple[Path, str, frozenset[str]]]:
    """``(path, relative, languages)`` for every file an ``enums:`` entry names, in config order."""
    for enum_source in config.enums:
        for path, relative in walk(config.root, enum_source.patterns, config.exclude, cache=cache):
            yield path, relative, _enum_languages(enum_source, path)


def _enum_languages(enum_source: EnumSource, path: Path) -> frozenset[str]:
    return frozenset(enum_source.languages) or frozenset(
        filter(None, [EXTENSIONS.get(path.suffix.lower())])
    )


def first_pass(
    config: CheckConfig,
    files: Iterable[SourceFile],
    *,
    read: Read = _read,
    enums: Iterable[tuple[Path, str, frozenset[str]]] | None = None,
    cache: ScanCache | None = None,
) -> Tree:
    """Read and tokenize ``files``, and index them with the configured enum files.

    ``read`` reads each file (the gate passes a ``Snapshot``'s); ``enums`` is
    the enum files to index, ``enum_files(config)`` when not given. The index
    is built in one order whatever the ``cache`` holds: the enum files in
    config order (each in its languages, sorted), then every source that is
    not one of them, in walk order; the cache only saves the tokenizing.
    """
    enum_list = list(enum_files(config, cache=cache) if enums is None else enums)
    files = list(files)
    if cache is not None and read is _read:
        read = cache.read(read)
    texts: dict[Path, tuple[str | None, str | None]] = {}
    for path, _, _ in enum_list:
        if path not in texts:
            texts[path] = read(path)
    for source in files:
        if source.path not in texts:
            texts[source.path] = read(source.path)
    # A file that is a source and an enum file in the same language is tokenized once.
    wanted = {(source.path, source.language) for source in files}
    if cache is None:
        return _first_pass(enum_list, files, texts, wanted)
    digests = {path: text_digest(text) for path, (text, _) in texts.items() if text is not None}
    matching = cache.config_digest(config.event_types)
    cache.prefetch(
        [
            *(
                (digests[path], language)
                for path, _, languages in enum_list
                if path in digests
                for language in languages
            ),
            *(
                (digests[source.path], source.language)
                for source in files
                if source.path in digests
            ),
        ],
        matching=matching,
    )
    symbols = SymbolIndex()
    parsed: list[Parsed] = []
    seen: set[Path] = set()
    skipped: dict[str, SkippedFile] = {}
    for path, relative, languages in enum_list:
        text, why = texts[path]
        if text is None:
            skipped.setdefault(relative, SkippedFile(relative, why or SKIP_UNREADABLE))
            continue
        for language in sorted(languages):
            ops = cache.symbol_ops(digests[path], language, text, keep=(path, language) in wanted)
            symbols.replay(ops, source=relative)
        seen.add(path)
    for source in files:
        text, why = texts[source.path]
        if text is None:
            skipped.setdefault(
                source.relative, SkippedFile(source.relative, why or SKIP_UNREADABLE)
            )
            continue
        digest = digests[source.path]
        if source.path not in seen:
            ops = cache.symbol_ops(digest, source.language, text, keep=True)
            symbols.replay(ops, source=source.relative)
        parsed.append(Parsed(source, text, None, digest))
    return Tree(
        symbols,
        tuple(parsed),
        tuple(skipped[path] for path in sorted(skipped)),
        cache,
        matching,
    )


def _first_pass(
    enum_list: list[tuple[Path, str, frozenset[str]]],
    files: list[SourceFile],
    texts: Mapping[Path, tuple[str | None, str | None]],
    wanted: set[tuple[Path, str]],
) -> Tree:
    """``first_pass`` with no cache: every file tokenized, its tokens kept on the tree."""
    symbols = SymbolIndex()
    parsed: list[Parsed] = []
    seen: set[Path] = set()
    skipped: dict[str, SkippedFile] = {}
    lexed: dict[tuple[Path, str], list[Token]] = {}
    for path, relative, languages in enum_list:
        text, why = texts[path]
        if text is None:
            skipped.setdefault(relative, SkippedFile(relative, why or SKIP_UNREADABLE))
            continue
        for language in sorted(languages):
            tokens = lexed.get((path, language))
            if tokens is None:
                tokens = tokenize(text, language)
                if (path, language) in wanted:
                    lexed[(path, language)] = tokens
            symbols.index_tokens(tokens, language, source=relative)
        seen.add(path)
    for source in files:
        text, why = texts[source.path]
        if text is None:
            skipped.setdefault(
                source.relative, SkippedFile(source.relative, why or SKIP_UNREADABLE)
            )
            continue
        tokens = lexed.pop((source.path, source.language), None)
        if tokens is None:
            tokens = tokenize(text, source.language)
        if source.path not in seen:
            symbols.index_tokens(tokens, source.language, source=source.relative)
        parsed.append(Parsed(source, text, tokens))
    return Tree(symbols, tuple(parsed), tuple(skipped[path] for path in sorted(skipped)))


def second_pass(
    config: CheckConfig, tree: Tree, *, explain: bool = False, skip_quiet: bool = False
) -> Iterator[FileCalls]:
    """Each file's call sites, matched against the event types (with none, nothing matches).

    ``explain`` gives each file an evaluator whose dynamic values say why they
    were not read, which only ``tripl check --list`` shows. ``skip_quiet``
    leaves out a file the tree's cache knows has no matched call and that has
    no ``tripl-check-ignore`` marker, which ``scan()`` and the gate's base scan
    have no use for: nothing in it is an item or a marker.
    """
    cache = tree.cache
    matching = tree.matching
    for source, text, tokens, digest in tree.parsed:
        language = source.language
        known: bool | None = None
        if cache is not None and matching is not None:
            known = cache.matched(matching, digest, language)
            if known is False and skip_quiet and KEYWORD not in text:
                continue
        if tokens is None:
            assert cache is not None  # a tree without a cache keeps every file's tokens
            tokens = cache.tokens(digest, language, text)
        calls = find_calls(tokens, language, text)
        pairs = [(call, _first_match(config.event_types, call, language)) for call in calls]
        places = FilePlaces(tokens, language, text)
        matched = tuple(_unmatch_declarations(pairs, places))
        if cache is not None:
            hit = any(found is not None for _, found in matched)
            if matching is not None and known is None:
                cache.set_matched(matching, digest, language, hit)
            if not hit and KEYWORD not in text:
                # The gate's base scan leaves the file out (above) when its text is the same.
                cache.forget_tokens(digest, language)
        yield FileCalls(
            source,
            text,
            tokens,
            LineIndex(text),
            Evaluator(tree.symbols, language, explain=explain, places=places),
            matched,
            places,
        )


def _unmatch_declarations(
    pairs: list[tuple[Call, tuple[EventTypeSpec, CallSpec] | None]], places: FilePlaces
) -> list[tuple[Call, tuple[EventTypeSpec, CallSpec] | None]]:
    """``pairs`` with every function DECLARATION a call spec matched left unmatched.

    ``find_calls`` reads some declarations as calls (``fun track(event: String) {``,
    Swift ``init(...) {``, Java ``void f(...) throws X {``), and a spec naming
    the function then matched its own declaration, so plain ``tripl check``
    sent it as a tracking call with its parameter names as values. A bare call
    whose ``end`` is a parameter list's end is that declaration, by the rule
    ``--list`` uses (``scopes.FunctionScope.signature_end`` and
    ``ScopeIndex.bodiless``). The scope index is built only for a file where a
    bare call matched, so a file with no candidate pays nothing.
    """
    if not any(hit is not None and call.selector is None for call, hit in pairs):
        return pairs
    scopes = places.scopes
    declarations = scopes.bodiless.union(scope.signature_end for scope in scopes.functions)
    return [
        (call, None if call.selector is None and call.end in declarations else hit)
        for call, hit in pairs
    ]


def _first_match(
    event_types: Iterable[EventTypeSpec], call: Call, language: str
) -> tuple[EventTypeSpec, CallSpec] | None:
    """The spec ``call`` goes to: of those that match, the one requiring the most
    argument ``labels`` (so ``log(eventName:)`` reaches its own spec even when a
    spec for any ``log`` comes first), then the first in the config."""
    best: tuple[EventTypeSpec, CallSpec] | None = None
    for event_type in event_types:
        for spec in event_type.calls:
            if best is not None and len(spec.labels) <= len(best[1].labels):
                continue
            if spec.matches(call, language):
                best = event_type, spec
    return best


def call_origin(source: SourceFile, call: Call, lines: LineIndex) -> Origin:
    """Where ``call`` is: its first and last character, and its callee or selector."""
    line, column = lines.position(call.offset)
    end_line, end_column = lines.position(max(call.end - 1, call.offset))
    snippet = call.selector if call.selector is not None else call.callee
    return Origin(source.relative, line, column, end_line, end_column + 1, snippet)


# --- one call -> items ------------------------------------------------------------
@dataclass
class _Collected:
    name: Value | None = None
    fields: dict[str, Value] | None = None
    properties: Value | None = None
    # Target (keyed as `Read.targets` keys it) -> the key of the call spec that
    # gave its value instead of one argument: `SPEC_SET` (a constant) or
    # `SPEC_COMPOSE` (a template over several arguments).
    from_spec: dict[str, str] = field(default_factory=dict)
    # Target (keyed the same way) -> the one argument its value was read from.
    sources: dict[str, _Source] = field(default_factory=dict)
    # Targets that share an argument with a composed choice, and the rows of
    # values they take together (`compose.linked`); `call_items` expands each
    # group as one, so it pairs no values the call cannot send together.
    linked: list[tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]] = field(default_factory=list)


# An argument of a call: its index, or the key path inside the object argument.
_Source = tuple[str, int | str]


def collect_call(
    call: Call, spec: CallSpec, event_type: EventTypeSpec, evaluator: Evaluator
) -> _Collected:
    """The value each target ``spec`` maps gets from ``call``; the last one assigned wins."""
    collected = _Collected(fields={})
    for arg in call.args:
        mapped, target = spec.target_for(arg)
        if spec.object_arg is not None and arg.index == spec.object_arg and arg.label is None:
            _object_arg(arg, spec, event_type, evaluator, collected)
            continue
        if not mapped or target is None:
            continue
        _assign(
            collected,
            event_type.resolve_target(target),
            _evaluate(evaluator, arg, target),
            ("arg", arg.index),
        )
    for link in call.chain:
        target = spec.chain.get(link.method)
        if target is None or not link.args:
            continue
        _assign(
            collected,
            event_type.resolve_target(target),
            _evaluate(evaluator, link.args[0], target),
        )
    # Last: what the helper builds or fixes in its body wins over an argument
    # the default label mapping led to the same field.
    choices: dict[str, Template] = {}
    parts: dict[Placeholder, tuple[_Source, Value]] = {}
    if spec.composed:
        parts = _placeholder_values(call, spec, evaluator)
        values = {placeholder: value for placeholder, (_, value) in parts.items()}
        for target, template in spec.composed.items():
            resolved = event_type.resolve_target(target)
            value = composed(template, values)
            if value is None:
                # An argument it names is not passed: no field, as for `args`,
                # even if the default label mapping read one of the same name.
                _unassign(collected, resolved)
                continue
            _assign(collected, resolved, value)
            collected.from_spec[_read_key(resolved)] = SPEC_COMPOSE
            if value.kind == "choices":
                choices[_read_key(resolved)] = template
    for target, fixed in spec.fixed.items():
        resolved = event_type.resolve_target(target)
        _assign(collected, resolved, literal_text(fixed))
        collected.from_spec[_read_key(resolved)] = SPEC_SET
    if choices:
        plain = {
            slot: (source, value)
            for slot, source in collected.sources.items()
            if (value := _slot_value(collected, slot)) is not None
        }
        collected.linked = linked(choices, parts, plain)
    return collected


def _placeholder_values(
    call: Call, spec: CallSpec, evaluator: Evaluator
) -> dict[Placeholder, tuple[_Source, Value]]:
    """The argument and value of every one ``spec.composed`` names, by label, key or position.

    A label is the call's own argument label first, then a key of the object
    argument; a position counts the unlabelled arguments as ``positional``
    does (every argument of an Objective-C message).
    """
    wanted = {
        placeholder for template in spec.composed.values() for placeholder in template.placeholders
    }
    found: dict[Placeholder, tuple[_Source, Value]] = {}
    object_keys: dict[str, Value] = {}
    for arg in call.args:
        if not arg.tokens:
            continue
        if spec.object_arg is not None and arg.index == spec.object_arg and arg.label is None:
            value = evaluator.evaluate(arg.tokens)
            if value.kind == "entries":
                object_keys = dict(_flatten(value.entries))
            continue
        for placeholder in (
            Placeholder(label=arg.label) if arg.label is not None else None,
            Placeholder(position=arg.index)
            if arg.label is None or spec.objc_selector is not None
            else None,
        ):
            if placeholder in wanted and placeholder not in found:
                found[placeholder] = (("arg", arg.index), _part_value(evaluator, arg, spec))
    for placeholder in wanted:
        if placeholder not in found and placeholder.label in object_keys:
            key = placeholder.label
            found[placeholder] = (("key", key), object_keys[key])
    return found


def _part_value(evaluator: Evaluator, arg: Arg, spec: CallSpec) -> Value:
    """``arg`` read as a template part, the way its own mapping reads it.

    An argument that also goes to a field is evaluated with that field's name
    as the hint (``_evaluate``), so a Swift implicit member such as ``.paywall``
    resolves to the same enum case in the field and in the template; read
    another way, ``linked`` could not pair the two and would send combinations
    the call never does.
    """
    mapped, target = spec.target_for(arg)
    if mapped and target is not None:
        return _evaluate(evaluator, arg, target)
    return evaluator.evaluate(arg.tokens, field=arg.label)


def _read_key(target: str) -> str:
    """``target`` keyed as ``Read.targets`` keys it: ``field:<x>`` only for a reserved name."""
    return target if target in RESERVED_TARGETS else field_target(target.removeprefix(FIELD_PREFIX))


def _evaluate(evaluator: Evaluator, arg: Arg, target: str) -> Value:
    hint = target.removeprefix(FIELD_PREFIX) if target not in (NAME, NAME_IGLU) else None
    return evaluator.evaluate(arg.tokens, field=hint or arg.label)


def _object_arg(
    arg: Arg,
    spec: CallSpec,
    event_type: EventTypeSpec,
    evaluator: Evaluator,
    collected: _Collected,
) -> None:
    value = evaluator.evaluate(arg.tokens)
    if value.kind != "entries":
        return
    labels = {**(spec.args or {}), **spec.shorthands}
    for key, entry in _flatten(value.entries):
        target = labels.get(key)
        if target is not None:
            _assign(collected, event_type.resolve_target(target), entry, ("key", key))


def _flatten(entries: Iterable[tuple[str, Value]], prefix: str = "") -> Iterator[tuple[str, Value]]:
    for key, value in entries:
        path = f"{prefix}{key}"
        yield path, value
        if value.kind == "entries":
            yield from _flatten(value.entries, f"{path}.")


def _assign(
    collected: _Collected, target: str, value: Value, source: _Source | None = None
) -> None:
    """``target`` takes ``value``, read from the argument ``source`` (None: from no one)."""
    if value.kind == "absent" or target == VALUE_NUMBER:
        return  # the numeric value is no plan field: nothing to check
    slot = NAME if target == NAME_IGLU else _read_key(target)
    collected.sources.pop(slot, None)
    if source is not None and target not in (NAME_IGLU, PROPERTIES):
        collected.sources[slot] = source  # the Iglu name is a part of what it read
    if target == NAME:
        collected.name = value
    elif target == NAME_IGLU:
        collected.name = _iglu_name(value)
    elif target == PROPERTIES:
        collected.properties = value
    else:
        assert collected.fields is not None
        collected.fields[target.removeprefix(FIELD_PREFIX)] = value


def _unassign(collected: _Collected, target: str) -> None:
    """``target`` takes no value: the call sends no such field (or no name)."""
    slot = NAME if target == NAME_IGLU else _read_key(target)
    collected.sources.pop(slot, None)
    if slot == NAME:
        collected.name = None
    else:
        assert collected.fields is not None
        collected.fields.pop(target.removeprefix(FIELD_PREFIX), None)


def _slot_value(collected: _Collected, slot: str) -> Value | None:
    """The value ``collected`` holds for ``slot``, a target keyed as ``Read.targets`` keys it."""
    if slot == NAME:
        return collected.name
    return (collected.fields or {}).get(slot.removeprefix(FIELD_PREFIX))


def _iglu_name(value: Value) -> Value:
    if value.kind != "text" or value.text is None:
        return value
    match = _IGLU.fullmatch(value.text)
    return Value("text", text=match.group(1), constants=value.constants) if match else value


def _options(value: Value | None) -> list[str | None]:
    """Every concrete value ``value`` may take; ``[None]`` means dynamic/unknown."""
    if value is None:
        return [None]
    if value.kind == "text":
        return [value.text]
    if value.kind == "choices":
        return list(value.choices)
    return [None]


def _properties(value: Value | None) -> dict[str, Any] | None:
    if value is None or value.kind != "entries":
        return None
    return {
        key: entry.text if entry.kind == "text" and not entry.interpolated else None
        for key, entry in value.entries
    }


def call_items(
    collected: _Collected,
    event_type: str,
    origin: Origin,
    *,
    suppressions: tuple[Suppression, ...] = (),
) -> list[CheckItem]:
    """The items one call's collected values expand into: what ``tripl check`` sends for it.

    Every item carries ``suppressions``, the markers covering the call, and the
    constants the call read its name and its property keys from (``lint.py``).
    """
    constants = _constants(collected)
    fields = collected.fields or {}
    dynamic_targets = [
        target
        for target, value in (
            (NAME, collected.name),
            *((field_target(name), value) for name, value in fields.items()),
        )
        if value is not None and not value.is_known
    ]
    if collected.properties is not None and collected.properties.kind not in ("entries",):
        dynamic_targets.append(PROPERTIES)
    names = _options(collected.name)
    field_names = list(fields)
    field_options = [_options(fields[name]) for name in field_names]
    known = any(option is not None for option in names) or any(
        option is not None for options in field_options for option in options
    )
    properties = _properties(collected.properties)
    if not known:
        return [
            CheckItem(
                origin=origin,
                event_type=event_type,
                name=None,
                fields={name: None for name in field_names},
                properties=properties,
                complete=False,
                dynamic=tuple(dynamic_targets) or (NAME,),
                sendable=False,
                suppressions=suppressions,
                constants=constants,
            )
        ]
    # One axis per target, or per group of targets `compose` linked: a group
    # expands as its rows, so its values stay paired as the call sends them.
    axes: list[tuple[tuple[str, ...], list[tuple[str | None, ...]]]] = [
        (slots, list(rows)) for slots, rows in collected.linked
    ]
    grouped = {slot for slots, _ in axes for slot in slots}
    for slot, options in (
        (NAME, names),
        *(
            (field_target(name), options)
            for name, options in zip(field_names, field_options, strict=True)
        ),
    ):
        if slot not in grouped:
            axes.append(((slot,), [(option,) for option in options]))
    items: list[CheckItem] = []
    for combination in itertools.islice(
        itertools.product(*(rows for _, rows in axes)), MAX_EXPANSION
    ):
        chosen = {
            slot: value
            for (slots, _), row in zip(axes, combination, strict=True)
            for slot, value in zip(slots, row, strict=True)
        }
        items.append(
            CheckItem(
                origin=origin,
                event_type=event_type,
                name=chosen[NAME],
                fields={name: chosen[field_target(name)] for name in field_names},
                properties=properties,
                complete=False,
                dynamic=tuple(dynamic_targets),
                suppressions=suppressions,
                constants=constants,
            )
        )
    return items


def _constants(collected: _Collected) -> tuple[ConstantUse, ...]:
    """The constants ``collected``'s name and its properties' keys were read from, each once."""
    uses: list[ConstantUse] = []
    if collected.name is not None and collected.name.kind == "text":
        uses.extend(
            ConstantUse(entry.path, entry.value, source=entry.source)
            for entry in collected.name.constants
        )
    if collected.properties is not None and collected.properties.kind == "entries":
        uses.extend(
            ConstantUse(entry.path, entry.value, key, entry.source)
            for key, entries in collected.properties.key_constants
            for entry in entries
        )
    return tuple(dict.fromkeys(uses))
