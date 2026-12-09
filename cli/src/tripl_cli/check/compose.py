"""A call spec's ``compose``: one field built from several arguments of the call.

An SDK wrapper may send one field made of two arguments, as a screen view whose
page is ``"<screen>/<id>"``, built from ``screen:`` and ``id:``. A template
names the arguments it reads in braces::

    compose: {page: "{screen}/{id}"}

A placeholder is an argument label, as ``args`` names one (a Swift label, a
Kotlin named argument, an Objective-C selector part, or a key of the
``object_arg`` object, nested keys as ``a.b``), or an argument position, as
``positional`` counts them (``{0}`` is the first argument when it has no
label; for an Objective-C selector, its first argument whatever the label).
``{{`` and ``}}`` are a literal brace.

The field is text when every part is, one of several values when a part is a
choice between constants, and dynamic when any part is: then it keeps that
part's reason, so ``--list`` explains it as it would the argument. A call that
passes no argument for a placeholder, or passes ``null``, does not send the
field, as a mapped argument it does not pass sends nothing, even when the
default label mapping would read the field from an argument of its own name.

An argument a template reads may also be mapped to a field of its own. When it
is a choice (``c ? "signup" : "login"``), both fields take the same branch:
``linked`` pairs them, so the check never sends a combination the call cannot.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Hashable, Mapping
from dataclasses import dataclass

from tripl_cli.check.model import REASON_CONCATENATION
from tripl_cli.check.symbols import MAX_CHOICES
from tripl_cli.check.values import Value, dynamic, text
from tripl_cli.errors import TriplConfigError

# A label as `labels:` reads one (letters of any script, digits, `_`, `$`), in
# dotted segments for a nested key of an object argument; or a position.
_LABEL = r"[^\W\d][\w$]*"
_PLACEHOLDER = re.compile(rf"(?:{_LABEL})(?:\.{_LABEL})*|\d+")
_PIECE = re.compile(r"\{\{|\}\}|\{([^{}]*)\}|[{}]")


@dataclass(frozen=True)
class Placeholder:
    """One ``{…}`` of a template: an argument label (or object key), or a position."""

    label: str | None = None
    position: int | None = None

    def __str__(self) -> str:
        return self.label if self.label is not None else str(self.position)


@dataclass(frozen=True)
class Template:
    """A ``compose`` template: literal text and placeholders, in order."""

    source: str
    parts: tuple[str | Placeholder, ...]

    @property
    def placeholders(self) -> tuple[Placeholder, ...]:
        """Each placeholder once, in the order the template first names it."""
        return tuple(dict.fromkeys(part for part in self.parts if isinstance(part, Placeholder)))


def parse_template(
    raw: str,
    where: str,
    *,
    selector: str | None = None,
    object_arg: int | None = None,
) -> Template:
    """``raw`` as a template; a malformed one, or one naming no argument, is exit 2.

    For an Objective-C ``selector``, a label must be one of its parts and a
    position one of its arguments. A dotted label names a nested key of the
    ``object_arg`` object, so it needs one.
    """
    for found in _PIECE.finditer(raw):
        piece = found.group(0)
        if piece in ("{{", "}}"):
            continue
        if piece in ("{", "}"):
            raise TriplConfigError(
                f"{where}: {raw!r} has a lone {piece!r}; write {piece * 2!r} for a brace."
            )
        name = (found.group(1) or "").strip()
        if not _PLACEHOLDER.fullmatch(name):
            raise TriplConfigError(
                f"{where}: {{{found.group(1)}}} in {raw!r} is not an argument label "
                "or position; name one, e.g. {screen} or {0}."
            )
        placeholder = _placeholder(name)
        _check_placeholder(placeholder, raw, where, selector=selector, object_arg=object_arg)
    template = Template(raw, tuple(_split(raw)))
    if not template.placeholders:
        raise TriplConfigError(
            f"{where}: {raw!r} names no argument; a constant value goes under `set:`."
        )
    return template


def _split(raw: str) -> list[str | Placeholder]:
    """``raw``'s literal runs and placeholders, ``{{``/``}}`` read as braces (already valid)."""
    parts: list[str | Placeholder] = []
    literal: list[str] = []
    last = 0
    for found in _PIECE.finditer(raw):
        literal.append(raw[last : found.start()])
        last = found.end()
        piece = found.group(0)
        if piece in ("{{", "}}"):
            literal.append(piece[0])
            continue
        name = (found.group(1) or "").strip()
        if "".join(literal):
            parts.append("".join(literal))
        literal = []
        parts.append(_placeholder(name))
    literal.append(raw[last:])
    if "".join(literal):
        parts.append("".join(literal))
    return parts


def _placeholder(name: str) -> Placeholder:
    # `isdecimal`, as `\d` matches: `²` is a digit to `isdigit` but no number
    # `int` reads, and `_PLACEHOLDER` took it for a label.
    return Placeholder(position=int(name)) if name.isdecimal() else Placeholder(label=name)


def _check_placeholder(
    placeholder: Placeholder,
    raw: str,
    where: str,
    *,
    selector: str | None,
    object_arg: int | None,
) -> None:
    label = placeholder.label
    if selector is not None:
        selector_parts = selector.rstrip(":").split(":")
        if label is not None and label not in selector_parts:
            raise TriplConfigError(
                f"{where}: {{{label}}} in {raw!r} is not a part of the selector "
                f"{selector!r} (its parts are {', '.join(selector_parts)})."
            )
        if placeholder.position is not None and placeholder.position >= len(selector_parts):
            raise TriplConfigError(
                f"{where}: {{{placeholder.position}}} in {raw!r} is past the selector "
                f"{selector!r}, which takes {len(selector_parts)} argument(s) from {{0}}."
            )
    if label is not None and "." in label and object_arg is None:
        raise TriplConfigError(
            f"{where}: {{{label}}} in {raw!r} names a nested key, which only an "
            "`object_arg` object has; name an argument label."
        )


def composed(template: Template, values: Mapping[Placeholder, Value | None]) -> Value | None:
    """The field ``template`` builds from ``values``, one per placeholder; None when one is missing.

    A missing or ``null`` argument sends no field. A dynamic part makes the
    field dynamic, with that part's reason; a dictionary part, or more than
    ``symbols.MAX_CHOICES`` combinations, makes it a ``concatenation``.
    """
    parts: dict[Placeholder, Value] = {}
    for placeholder in template.placeholders:
        value = values.get(placeholder)
        if value is None or value.kind == "absent":
            return None
        parts[placeholder] = value
    for value in parts.values():
        if value.kind == "dynamic":
            return value
    options: dict[Placeholder, tuple[str, ...]] = {}
    for placeholder, value in parts.items():
        if value.kind == "text" and value.text is not None:
            options[placeholder] = (value.text,)
        elif value.kind == "choices":
            options[placeholder] = value.choices
        else:
            return dynamic(reason=REASON_CONCATENATION, expression=template.source)
    names = list(options)
    built: dict[str, None] = {}
    for combination in itertools.product(*(options[name] for name in names)):
        built[fill(template, dict(zip(names, combination, strict=True)))] = None
        if len(built) > MAX_CHOICES:
            return dynamic(reason=REASON_CONCATENATION, expression=template.source)
    if len(built) > 1:
        return Value("choices", choices=tuple(built))
    interpolated = any(value.interpolated for value in parts.values())
    constants = tuple(entry for value in parts.values() for entry in value.constants)
    return text(next(iter(built)), interpolated=interpolated, constants=constants)


def fill(template: Template, chosen: Mapping[Placeholder, str]) -> str:
    """``template`` with each placeholder replaced by its ``chosen`` text."""
    return "".join(part if isinstance(part, str) else chosen[part] for part in template.parts)


def _options(value: Value) -> tuple[str, ...] | None:
    """The texts ``value`` may be, when it is one or a choice of several; else None."""
    if value.kind == "text" and value.text is not None:
        return (value.text,)
    if value.kind == "choices":
        return value.choices
    return None


def linked(
    templates: Mapping[str, Template],
    parts: Mapping[Placeholder, tuple[Hashable, Value]],
    plain: Mapping[str, tuple[Hashable, Value]],
) -> list[tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]]:
    """Slots whose values share an argument, with the rows of values they take together.

    ``templates`` are the slots built as a choice; ``parts`` the argument (any
    key naming it once) and value of each placeholder; ``plain`` the slots
    read straight from one argument. Slots sharing an argument with a choice
    form one group: each row is one branch of every argument in it, so a
    template's ``{flow}`` and the ``flow`` field it is also mapped to never
    disagree. A slot sharing nothing is left out: it expands on its own.
    Rows are capped at ``symbols.MAX_CHOICES``, as the choices themselves are.
    """
    sources: dict[str, dict[Hashable, tuple[str, ...]]] = {}
    for slot, template in templates.items():
        known: dict[Hashable, tuple[str, ...]] = {}
        for placeholder in template.placeholders:
            if placeholder not in parts:
                break
            source, value = parts[placeholder]
            options = _options(value)
            if options is None:
                break
            known.setdefault(source, options)
        else:
            sources[slot] = known
    groups: list[tuple[list[str], dict[Hashable, tuple[str, ...]]]] = []
    for slot, needed in sources.items():
        joined = [group for group in groups if group[1].keys() & needed.keys()]
        merged: tuple[list[str], dict[Hashable, tuple[str, ...]]] = ([slot], dict(needed))
        for group in joined:
            groups.remove(group)
            merged = (group[0] + merged[0], {**group[1], **merged[1]})
        groups.append(merged)
    found: list[tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]] = []
    for slots, branches in groups:
        reads = {
            slot: source
            for slot, (source, value) in plain.items()
            if slot not in slots and branches.get(source) == _options(value)
        }
        if len(slots) + len(reads) < 2 or all(len(texts) < 2 for texts in branches.values()):
            continue
        order = list(branches)
        rows: dict[tuple[str, ...], None] = {}
        for combination in itertools.product(*(branches[source] for source in order)):
            branch = dict(zip(order, combination, strict=True))
            row = tuple(
                fill(
                    templates[slot],
                    {p: branch[parts[p][0]] for p in templates[slot].placeholders},
                )
                for slot in slots
            ) + tuple(branch[source] for source in reads.values())
            rows[row] = None
            if len(rows) >= MAX_CHOICES:
                break
        found.append(((*slots, *reads), tuple(rows)))
    return found
