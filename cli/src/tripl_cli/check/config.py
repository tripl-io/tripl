"""``.tripl/check.yml``: which calls in the code send which event type, and how.

The user's OWN tracking wrapper is the primary thing configured here; the SDK
presets (``presets.py``) are shorthands for the common vendors. Configuration is
PER EVENT TYPE, because a project tracks different kinds of events differently
— structured events through one wrapper, screen views through another, legacy
flat events through a third::

    project: my-app
    branch: null                 # optional; --branch overrides
    branch_if_exists: null       # optional: like branch, but main when it is missing or ended
    plan_branch_pattern: null    # optional: a regex finding the plan branch in that name
    revision: null               # optional: a plan revision id to pin; --revision overrides
    sources: ["Sources/**", "web/src/**"]
    exclude: ["**/Generated/**"]
    enums:
      - file: "Sources/**/Events.swift"
        languages: [swift]
    event_types:
      se:                        # a plan event type name
        calls:
          - function: "Analytics.shared.log"
            args: {category: category, action: action, label: label, properties: properties}
          - objc_selector: "trackWithCategory:action:label:"
      page: {preset: snowplow_screen_view}
      legacy:
        calls: [{function: "Analytics.shared.logEvent", name_arg: 0, properties_arg: parameters}]

A call spec names its call ONE way — ``function`` (a dotted callee, matched on
whole segments from the right, so ``Analytics.shared.log`` also matches
``self.analytics.shared.log``, and ``ScreenView`` also matches Swift's
``ScreenView.init``), ``pattern`` (a regex over the whole normalised
callee, or over the type of a Swift ``Type.init`` call) or ``objc_selector``
— and then says where each plan field comes from:

``args``
    argument label -> target. Swift ``label:`` and Kotlin ``label =`` labels,
    Objective-C selector parts, and (with ``object_arg``) the keys of an object
    literal. Without ``args`` a label maps to the field of the same name, and a
    selector part to the word after ``With`` (``trackWithCategory:`` -> category).
``positional``
    target per argument position, for unlabelled arguments.
``chain``
    builder method -> target, for calls followed by ``.label("x")``-style chains.
``object_arg``
    the position of an argument that is an object literal of labelled values
    (``trackStructEvent({category, action})``); nested keys read as ``a.b``.
``name_arg`` / ``properties_arg``
    shorthands: an int is a position, a string a label.
``labels``
    argument labels the call must carry (``[eventName]``), to send overloads of
    one callee (``log(category:action:)``, ``log(eventName:)``) to their own
    specs. Of the specs that match a call, the one naming the most labels wins,
    then the first in the file; without ``labels`` a spec matches whatever the
    call's labels, as before.
``set``
    target -> a constant value every matched call sends for it, for a helper
    that fixes a field in its own body (``logAuthEvent(action:)`` always sends
    category ``auth``): ``{category: auth}``. Read as a literal argument would
    be; a target an argument is also mapped to is a config error.
``compose``
    target -> a template building its value from several arguments, named in
    braces as ``args`` and ``positional`` name them: ``{page: "{screen}/{id}"}``
    (``compose.py``). Dynamic when any part is; a target an argument is also
    mapped to, or that ``set`` gives, is a config error.

A target is a plan field name, or one of the reserved targets ``name`` (the
event's name/identity), ``name:iglu`` (the event name inside an Iglu schema
URI) and ``properties`` (a free-form dictionary whose literal keys are checked
as field names). ``field:<x>`` addresses a plan field literally called ``name``
or ``properties``; ``null`` ignores the argument.

``tripl codegen`` reads the same file. An event type opts in with a ``codegen``
block, and a top-level ``codegen`` block holds what is shared::

    codegen:
      out: {swift: "Sources/Tracking/Generated", ts: "web/src/tracking"}
      languages: [swift, kotlin, ts]      # the default for every event type
      kotlin_package: com.example.tracking
    event_types:
      se:
        calls:
          - function: "Analytics.shared.log"
            args: {category: category, action: action, label: label, properties: properties}
        codegen:
          style: structured     # structured | screen_view | named | self_describing
          transport:
            swift: "Analytics.shared.log"
            ts: {function: "analytics.log", import: "import { analytics } from './analytics';"}
          type_names: {namespace: AppEvents, category: EventCategory}
          template: {swift: ".tripl/templates/structured.swift.mustache"}

``style`` defaults from the preset (``segment_track``/``amplitude_log_event``
-> named, ``snowplow_structured`` -> structured, …), then from the plan (a name
rule -> structured, none -> named). A ``transport`` given as a bare function
reuses the argument mapping of the ``calls`` entry with the same ``function``;
without one the generated code forwards to the shared ``TriplDestination``.

The built-in output follows the industry-standard shapes; a team whose code has
ANOTHER shape builds it with custom templates, not with a switch per shape. Three
keys give those templates what they need::

    codegen:
      vars: {prefix: Acme}                 # top level: shared by every event type
    event_types:
      se:
        calls:
          - function: "AcmeEvent"
            args: {category: category, action: action, value: "value:number"}
        codegen:
          vars: {event_class: AcmeEvent}    # merged over the top-level vars
          transport: {kotlin: "AcmeEvent"}  # bare: reuses the `calls` mapping above
          template: {kotlin: templates/structured.kotlin.mustache}
          files:
            - {language: kotlin, template: templates/holder.kotlin.mustache,
               each: closed_fields, file: "{{vars.prefix}}{{names.pascal}}.kt"}

``vars``
    A flat map of name -> STRING (a number or boolean must be quoted), read by a
    template as ``{{vars.NAME}}``. Names are identifiers. An event type's own
    ``vars`` are merged over the top-level ones.
``files``
    Extra files per event type, rendered with the same context as its own file
    and written next to it. ``language`` is one of the event type's languages;
    ``template`` a path (relative like ``template``); ``file`` a bare file name
    with the language's extension (``.swift``, ``.kt``, ``.ts``) — no directory,
    no leading ``.`` — which may itself use ``{{…}}`` tags. With ``each``
    (``fields``, ``closed_fields`` or ``events``) the entry renders once per item
    of ``plan.<each>``, the item pushed over the context (and also as ``item``),
    so the name must contain a tag. Names must be unique (case-insensitively),
    and a rendered file must start with ``{{header}}``: ``--check`` compares these
    files and stale-file cleanup spares them like any other generated file.
``value:number``
    A reserved argument target for Snowplow's numeric ``value``: the generated
    structured / screen_view function takes an optional ``Double`` (Kotlin),
    ``Double?`` (Swift) or ``number`` (TS) parameter and forwards it as is.
    It takes effect in the argument mapping of a language's ``transport`` (its
    own, or the ``calls`` entry a bare-function transport reuses); a language
    without a transport forwards to ``TriplDestination``, which has no numeric
    value, so there it has no effect. ``tripl check`` ignores it (it is not a
    plan field); ``field:value`` still
    addresses a plan field called ``value``.

An optional top-level ``lint`` block turns on checks of names and keys that
need no plan (``lint.py``); without it nothing is linted::

    lint:
      characters: true           # non-ASCII, whitespace or a quote (default true)
      duplicates: true           # two constants of one object, one value (default true)
      name_pattern: "[a-z][a-z0-9_]*"   # optional; must match a whole event name
      key_pattern: "[a-z][a-z0-9_]*"    # optional; must match a whole field or property key
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from tripl_cli.check import yamlish
from tripl_cli.check.calls import Arg, Call
from tripl_cli.check.compose import Template, parse_template
from tripl_cli.check.lexer import LANGUAGE_ALIASES
from tripl_cli.errors import TriplConfigError
from tripl_cli.plan_branch_pattern import CONFIG_KEY, compile_pattern

CONFIG_DIR = ".tripl"
CONFIG_NAMES = ("check.yml", "check.yaml", "check.json")

NAME = "name"
NAME_IGLU = "name:iglu"
PROPERTIES = "properties"
# A codegen-only role: the Snowplow structured event's numeric ``value``, generated
# as an optional Double / number parameter and forwarded as is. Not a plan field
# (``field:value`` still addresses a plan field called ``value``).
VALUE_NUMBER = "value:number"
FIELD_PREFIX = "field:"
RESERVED_TARGETS = frozenset({NAME, NAME_IGLU, PROPERTIES, VALUE_NUMBER})


def field_target(name: str) -> str:
    """How a target names the plan field ``name``: ``field:<name>`` when it is reserved.

    One rule for every place a target is spelled (``--list``, the items plain
    check sends, ``--strict``'s findings), so a field called ``name`` is never
    read as the event's name nor ``properties`` as the properties argument.
    """
    return FIELD_PREFIX + name if name in RESERVED_TARGETS else name


DEFAULT_SOURCES = ("**/*",)
DEFAULT_EXCLUDES = (
    "**/.git/**",
    "**/node_modules/**",
    "**/Pods/**",
    "**/Carthage/**",
    "**/DerivedData/**",
    "**/.build/**",
    "**/build/**",
    "**/dist/**",
    "**/*.min.js",
)

_TOP_KEYS = frozenset(
    {
        "project",
        "branch",
        "branch_if_exists",
        "plan_branch_pattern",
        "revision",
        "root",
        "sources",
        "exclude",
        "enums",
        "event_types",
        "codegen",
        "lint",
    }
)
_LINT_KEYS = frozenset({"characters", "duplicates", "name_pattern", "key_pattern"})
_TYPE_KEYS = frozenset({"calls", "preset", "presets", "field_map", "codegen"})
_CODEGEN_TOP_KEYS = frozenset({"out", "languages", "kotlin_package", "vars"})
_CODEGEN_KEYS = frozenset(
    {"style", "languages", "transport", "type_names", "template", "schema", "vars", "files"}
)
_FILE_KEYS = frozenset({"language", "template", "file", "each"})
FILE_EACH: tuple[str, ...] = ("fields", "closed_fields", "events")
CODEGEN_EXTENSIONS: dict[str, str] = {"swift": "swift", "kotlin": "kt", "ts": "ts"}
_VAR_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TAG = re.compile(r"\{\{.*?\}\}", re.DOTALL)
_TRANSPORT_KEYS = frozenset(
    {"function", "args", "positional", "object_arg", "name_arg", "properties_arg", "import"}
)

STYLE_STRUCTURED = "structured"
STYLE_SCREEN_VIEW = "screen_view"
STYLE_NAMED = "named"
STYLE_SELF_DESCRIBING = "self_describing"
STYLES: tuple[str, ...] = (STYLE_STRUCTURED, STYLE_SCREEN_VIEW, STYLE_NAMED, STYLE_SELF_DESCRIBING)
CODEGEN_LANGUAGES: tuple[str, ...] = ("swift", "kotlin", "ts")
PRESET_STYLES: dict[str, str] = {
    "segment_track": STYLE_NAMED,
    "amplitude_log_event": STYLE_NAMED,
    "snowplow_structured": STYLE_STRUCTURED,
    "snowplow_screen_view": STYLE_SCREEN_VIEW,
    "snowplow_self_describing": STYLE_SELF_DESCRIBING,
}
_KOTLIN_PACKAGE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_TYPE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CALL_KEYS = frozenset(
    {
        "function",
        "pattern",
        "objc_selector",
        "receiver",
        "args",
        "positional",
        "chain",
        "object_arg",
        "name_arg",
        "properties_arg",
        "languages",
        "labels",
        "set",
        "compose",
    }
)
# Targets a call spec's `set` or `compose` can give: a value is one string, so
# never the properties dictionary, and never the codegen-only numeric value.
_GIVEN_REFUSED = frozenset({NAME_IGLU, PROPERTIES, VALUE_NUMBER})
_ENUM_KEYS = frozenset({"file", "files", "languages"})
_DEFAULT_LABELS = {
    "name": NAME,
    "event": NAME,
    "eventName": NAME,
    "event_name": NAME,
    "eventType": NAME,
    "event_type": NAME,
    "properties": PROPERTIES,
    "props": PROPERTIES,
    "parameters": PROPERTIES,
    "params": PROPERTIES,
    "eventProperties": PROPERTIES,
    "event_properties": PROPERTIES,
    "attributes": PROPERTIES,
    "extras": PROPERTIES,
}
_SELECTOR = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*:)+")
# A label as the lexer reads an identifier: a letter (any script) or `_`, then
# letters, digits, `_` or `$`; a Swift/Kotlin backquoted name is its inner text.
_LABEL = re.compile(r"[^\W\d][\w$]*")


@dataclass(frozen=True)
class CallSpec:
    """One way a call site sends an event of the owning type."""

    where: str
    function: str | None = None
    pattern: re.Pattern[str] | None = None
    objc_selector: str | None = None
    receiver: re.Pattern[str] | None = None
    args: Mapping[str, str | None] | None = None
    positional: tuple[str | None, ...] = ()
    # Labels `name_arg: event` / `properties_arg: info` name: mapped on top of
    # `args`, or of the default label mapping when there is no `args`.
    shorthands: Mapping[str, str | None] = field(default_factory=dict)
    chain: Mapping[str, str | None] = field(default_factory=dict)
    object_arg: int | None = None
    languages: frozenset[str] = frozenset()
    # Argument labels the call must carry, to tell overloads of one callee apart
    # (`log(category:action:)` / `log(eventName:)`). Empty: any arguments.
    labels: tuple[str, ...] = ()
    # Target -> the value every matched call sends for it: what the called
    # helper fixes in its own body (`logAuthEvent(action:)` always sends
    # category "auth"), read as if the call passed it as a literal.
    fixed: Mapping[str, str] = field(default_factory=dict)
    # Target -> the template it is built from out of several arguments
    # (`compose: {page: "{screen}/{id}"}`; `compose.py`).
    composed: Mapping[str, Template] = field(default_factory=dict)

    def mapped_targets(self) -> frozenset[str]:
        """Every target an argument, a position or a chain method maps to, ``null`` left out."""
        targets = [
            *(self.args or {}).values(),
            *self.shorthands.values(),
            *self.positional,
            *self.chain.values(),
        ]
        return frozenset(target for target in targets if target is not None)

    def matches(self, call: Call, language: str) -> bool:
        if self.languages and language not in self.languages:
            return False
        if self.labels:
            carried = {arg.label for arg in call.args}
            if not all(label in carried for label in self.labels):
                return False
        if self.objc_selector is not None:
            if call.selector != self.objc_selector:
                return False
            return self.receiver is None or self.receiver.search(call.callee) is not None
        if call.selector is not None:
            return False
        callee = _plain_callee(call.callee)
        # `ScreenView.init(screen:)` is the call `ScreenView(screen:)` spelled out,
        # so a spec that matches `ScreenView` matches it too, and so does
        # `let v: ScreenView = .init(screen:)` (`Call.implied_type`).
        built = initialized_type(callee, language) or call.implied_type
        if self.pattern is not None:
            if self.pattern.fullmatch(callee) is not None:
                return True
            return built is not None and self.pattern.fullmatch(built) is not None
        wanted = _plain_callee(self.function or "")
        if callee == wanted or callee.endswith("." + wanted):
            return True
        return built is not None and (built == wanted or built.endswith("." + wanted))

    def target_for(self, arg: Arg) -> tuple[bool, str | None]:
        """``(mapped, target)`` for one argument; ``mapped`` False means "not configured"."""
        if arg.label is not None and arg.label in self.shorthands:
            return True, self.shorthands[arg.label]
        if arg.label is not None and self.args is not None and arg.label in self.args:
            return True, self.args[arg.label]
        if self.objc_selector is not None:
            if arg.index < len(self.positional):
                return True, self.positional[arg.index]
            if self.args is None and arg.label is not None:
                return True, selector_field(arg.label)
            return False, None
        if arg.label is not None:
            if self.args is None:
                return True, default_target(arg.label)
            return False, None
        if arg.index < len(self.positional):
            return True, self.positional[arg.index]
        return False, None


@dataclass(frozen=True)
class Transport:
    """The call a generated adapter forwards to: the team's own wrapper.

    ``positional`` and ``labelled`` are the argument targets in call order;
    both empty means "no mapping known", and the style's default applies.
    ``object_arg`` (TS) wraps the labelled arguments into one object literal at
    that position, as ``trackStructEvent({category, action})`` takes them.
    """

    function: str
    positional: tuple[str | None, ...] = ()
    labelled: tuple[tuple[str, str | None], ...] = ()
    object_arg: int | None = None
    import_line: str | None = None

    @property
    def mapped(self) -> bool:
        return bool(self.positional or self.labelled)


@dataclass(frozen=True)
class ExtraFile:
    """One entry of a ``codegen.files`` list: one more file rendered from ``template``.

    ``file`` is a bare file name (no directory), itself a Mustache template over
    the same context, so ``"Acme{{names.pascal}}.kt"`` names one file per item
    when ``each`` is set (``fields``, ``closed_fields`` or ``events`` of ``plan``).
    """

    where: str
    language: str
    template: Path
    file: str
    each: str | None = None


@dataclass(frozen=True)
class CodegenSpec:
    """One event type's ``codegen`` block."""

    style: str | None = None
    languages: tuple[str, ...] = ()
    transport: Mapping[str, Transport] = field(default_factory=dict)
    type_names: Mapping[str, str] = field(default_factory=dict)
    templates: Mapping[str, Path] = field(default_factory=dict)
    schema: str | None = None
    vars: Mapping[str, str] = field(default_factory=dict)
    files: tuple[ExtraFile, ...] = ()


@dataclass(frozen=True)
class CodegenDefaults:
    """The top-level ``codegen`` block."""

    out: Mapping[str, Path] = field(default_factory=dict)
    out_root: Path | None = None
    languages: tuple[str, ...] = ()
    kotlin_package: str | None = None
    vars: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class EventTypeSpec:
    name: str
    calls: tuple[CallSpec, ...]
    field_map: Mapping[str, str] = field(default_factory=dict)
    presets: tuple[str, ...] = ()
    codegen: CodegenSpec | None = None

    def resolve_target(self, target: str) -> str:
        return self.field_map.get(target, target)


@dataclass(frozen=True)
class EnumSource:
    patterns: tuple[str, ...]
    languages: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LintConfig:
    """The plan-independent lint of names and keys (``lint.py``).

    On only when the check config has a ``lint:`` section; a bare ``lint:``
    turns on both rules that need no setting. Each pattern must match a whole
    event name (``name_pattern``) or a whole field or property key
    (``key_pattern``).
    """

    characters: bool = True
    duplicates: bool = True
    name_pattern: re.Pattern[str] | None = None
    key_pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class CheckConfig:
    path: Path | None
    root: Path
    project: str | None = None
    branch: str | None = None
    # A plan branch to read only while it exists and is open; the live main
    # plan otherwise. Never set together with ``branch``.
    branch_if_exists: str | None = None
    # A regex finding the plan branch name inside the name ``branch_if_exists``,
    # ``--branch-if-exists`` or TRIPL_PLAN_BRANCH gives (``plan_branch_pattern.py``).
    plan_branch_pattern: re.Pattern[str] | None = None
    # A stored plan revision the check is pinned to, so its verdicts do not
    # follow the live plan; moving it is a commit of its own.
    revision: str | None = None
    sources: tuple[str, ...] = DEFAULT_SOURCES
    exclude: tuple[str, ...] = DEFAULT_EXCLUDES
    enums: tuple[EnumSource, ...] = ()
    event_types: tuple[EventTypeSpec, ...] = ()
    codegen: CodegenDefaults = field(default_factory=CodegenDefaults)
    # None when the config has no `lint:` section: the lint is opt-in.
    lint: LintConfig | None = None


def default_target(label: str) -> str:
    """Where a label goes when a spec has no ``args``: the field of the same name,
    except the labels SDKs and wrappers use for the name and the property bag."""
    return _DEFAULT_LABELS.get(label, label)


def selector_field(part: str) -> str:
    """``trackWithCategory`` -> ``category``; ``action`` -> ``action``."""
    tail = part.rsplit("With", 1)[-1] if "With" in part else part
    return default_target(tail[:1].lower() + tail[1:] if tail else part)


# Asked for once per call spec of every call the scan finds: the same few
# thousand callees, over and over.
@lru_cache(maxsize=8192)
def _plain_callee(callee: str) -> str:
    return _CALLEE_NOISE.sub("", callee)


_CALLEE_NOISE = re.compile(r"\(\)|\[\]|\s")


# A Swift initializer called by name: a capitalised segment, then `.init`, or
# `.self.init` through the type's metatype. Swift types are capitalised by
# convention, which leaves out `self.init`, `super.init`, a metatype held in a
# variable and `factory().init`; `Self` names no type, and the implicit
# `.init(…)` writes none.
_SWIFT_INIT_CALL = re.compile(r"((?:.*\.)?([A-Z][A-Za-z0-9_]*))(?:\.self)?\.init")


@lru_cache(maxsize=8192)
def initialized_type(callee: str, language: str) -> str | None:
    """The type a Swift ``Type.init(…)`` call builds, as written before ``.init``; else None.

    ``ScreenView.init`` and ``ScreenView.self.init`` are ``ScreenView``, and
    ``Outer.ScreenView.init`` is ``Outer.ScreenView``: the callee of the same
    call written without ``.init``. Any other call, and any call in another
    language, is None.
    """
    if language != "swift":
        return None
    found = _SWIFT_INIT_CALL.fullmatch(_plain_callee(callee))
    if found is None or found.group(2) == "Self":
        return None
    return found.group(1)


# --- locating and loading ------------------------------------------------------
def find_config(start: Path) -> Path | None:
    """The nearest ``.tripl/check.{yml,yaml,json}`` at or above ``start``.

    Stops at the first directory holding ``.git`` (the repository root), so a
    checkout nested in another repository never picks up its parent's config.
    """
    directory = start.resolve()
    while True:
        for name in CONFIG_NAMES:
            candidate = directory / CONFIG_DIR / name
            if candidate.is_file():
                return candidate
        if (directory / ".git").exists() or directory.parent == directory:
            return None
        directory = directory.parent


def repository_root(start: Path) -> Path | None:
    """The nearest directory at or above ``start`` holding ``.git``, or ``None``.

    The same rule ``find_config`` stops at. A ``.git`` FILE counts, as in a
    worktree or a submodule, whose own root is what its CI checks out.
    """
    directory = start.resolve()
    while True:
        if (directory / ".git").exists():
            return directory
        if directory.parent == directory:
            return None
        directory = directory.parent


def load(path: Path) -> CheckConfig:
    """Read and validate one config file. Every problem is a ``TriplConfigError`` (exit 2)."""
    try:
        # `utf-8-sig`: a byte-order mark a Windows editor writes is no part of the first key.
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise TriplConfigError(f"check config {path} does not exist.") from None
    except OSError as exc:
        raise TriplConfigError(f"cannot read check config {path}: {exc}") from None
    except UnicodeDecodeError as exc:
        raise TriplConfigError(
            f"{path} is not valid UTF-8 (byte {exc.start}); save it as UTF-8."
        ) from None
    try:
        document = json.loads(raw) if path.suffix == ".json" else yamlish.loads(raw)
    except (ValueError, yamlish.YamlError) as exc:
        raise TriplConfigError(f"{path} is not valid: {exc}") from None
    except RecursionError:
        raise TriplConfigError(f"{path} is not valid: nested too deeply") from None
    directory = path.resolve().parent
    base = directory.parent if directory.name == CONFIG_DIR else directory
    return parse(document, path=path, base=base)


def parse(document: Any, *, path: Path | None, base: Path) -> CheckConfig:
    """Validate an already-parsed document. ``base`` is where relative globs start."""
    from tripl_cli.check.presets import preset_specs

    where = str(path) if path is not None else "check config"
    if document is None:
        document = {}
    top = _mapping(document, where)
    _known(top, _TOP_KEYS, where)
    root = base
    if top.get("root") is not None:
        root = (base / _text(top["root"], f"{where}: root")).resolve()
    event_types: list[EventTypeSpec] = []
    raw_types = _mapping(top.get("event_types") or {}, f"{where}: event_types")
    for type_name, body in raw_types.items():
        type_where = f"{where}: event_types.{type_name}"
        spec_body = _mapping(body if body is not None else {}, type_where)
        _known(spec_body, _TYPE_KEYS, type_where)
        calls: list[CallSpec] = []
        for number, call in enumerate(_list(spec_body.get("calls"), f"{type_where}.calls")):
            calls.append(parse_call(call, f"{type_where}.calls[{number}]"))
        presets = _names(spec_body.get("preset"), f"{type_where}.preset") + _names(
            spec_body.get("presets"), f"{type_where}.presets"
        )
        for preset in presets:
            calls.extend(preset_specs(preset, f"{type_where}.preset"))
        codegen: CodegenSpec | None = None
        if "codegen" in spec_body:  # a bare `codegen:` opts in with every default
            codegen = parse_codegen(
                spec_body["codegen"], f"{type_where}.codegen", calls=calls, base=base
            )
        if not calls and codegen is None:
            raise TriplConfigError(
                f"{type_where}: say how this event type is tracked, with `calls:` or `preset:`."
            )
        field_map = {
            str(key): _text(value, f"{type_where}.field_map.{key}")
            for key, value in _mapping(
                spec_body.get("field_map") or {}, f"{type_where}.field_map"
            ).items()
        }
        event_type = EventTypeSpec(str(type_name), tuple(calls), field_map, tuple(presets), codegen)
        for call in calls:
            check_given(call, event_type)
        event_types.append(event_type)
    enums: list[EnumSource] = []
    for number, item in enumerate(_list(top.get("enums"), f"{where}: enums")):
        enum_where = f"{where}: enums[{number}]"
        if isinstance(item, str):
            enums.append(EnumSource((item,)))
            continue
        body = _mapping(item, enum_where)
        _known(body, _ENUM_KEYS, enum_where)
        patterns = _names(body.get("file"), f"{enum_where}.file") + _names(
            body.get("files"), f"{enum_where}.files"
        )
        if not patterns:
            raise TriplConfigError(f"{enum_where}: needs `file:` (a glob).")
        enums.append(EnumSource(tuple(patterns), _languages(body.get("languages"), enum_where)))
    sources = tuple(_names(top.get("sources"), f"{where}: sources")) or DEFAULT_SOURCES
    exclude = DEFAULT_EXCLUDES + tuple(_names(top.get("exclude"), f"{where}: exclude"))
    project = top.get("project")
    branch = top.get("branch")
    branch_if_exists = top.get("branch_if_exists")
    if branch is not None and branch_if_exists is not None:
        raise TriplConfigError(
            f"{where}: `branch` and `branch_if_exists` both name the plan branch; keep one "
            "(`branch` fails the run when the branch does not exist, `branch_if_exists` "
            "reads main then)."
        )
    revision = top.get("revision")
    plan_branch_pattern = top.get(CONFIG_KEY)
    return CheckConfig(
        path=path,
        root=root,
        project=_text(project, f"{where}: project") if project is not None else None,
        branch=_text(branch, f"{where}: branch") if branch is not None else None,
        branch_if_exists=(
            _text(branch_if_exists, f"{where}: branch_if_exists")
            if branch_if_exists is not None
            else None
        ),
        plan_branch_pattern=(
            compile_pattern(
                _text(plan_branch_pattern, f"{where}: {CONFIG_KEY}"), f"{where}: {CONFIG_KEY}"
            )
            if plan_branch_pattern is not None
            else None
        ),
        revision=_text(revision, f"{where}: revision") if revision is not None else None,
        sources=sources,
        exclude=exclude,
        enums=tuple(enums),
        event_types=tuple(event_types),
        codegen=parse_codegen_defaults(top.get("codegen"), f"{where}: codegen", base=root),
        lint=parse_lint(top["lint"], f"{where}: lint") if "lint" in top else None,
    )


def parse_lint(raw: Any, where: str) -> LintConfig:
    """A ``lint:`` section; bare (``lint:``) or empty, it turns on the two rules with no setting."""
    body = _mapping(raw if raw is not None else {}, where)
    _known(body, _LINT_KEYS, where)
    switches: dict[str, bool] = {}
    for key in ("characters", "duplicates"):
        value = body.get(key, True)
        if not isinstance(value, bool):
            raise TriplConfigError(f"{where}.{key}: expected true or false, got {value!r}.")
        switches[key] = value
    return LintConfig(
        characters=switches["characters"],
        duplicates=switches["duplicates"],
        name_pattern=(
            None
            if body.get("name_pattern") is None
            else _regex(body["name_pattern"], f"{where}.name_pattern")
        ),
        key_pattern=(
            None
            if body.get("key_pattern") is None
            else _regex(body["key_pattern"], f"{where}.key_pattern")
        ),
    )


def parse_call(raw: Any, where: str) -> CallSpec:
    body = _mapping(raw, where)
    _known(body, _CALL_KEYS, where)
    kinds = [key for key in ("function", "pattern", "objc_selector") if body.get(key) is not None]
    if len(kinds) != 1:
        raise TriplConfigError(
            f"{where}: give exactly one of `function`, `pattern` or `objc_selector`"
            + (f" (got {', '.join(kinds)})" if kinds else "")
            + "."
        )
    function: str | None = None
    pattern: re.Pattern[str] | None = None
    selector: str | None = None
    receiver: re.Pattern[str] | None = None
    if body.get("function") is not None:
        function = _text(body["function"], f"{where}.function")
    if body.get("pattern") is not None:
        pattern = _regex(body["pattern"], f"{where}.pattern")
    if body.get("objc_selector") is not None:
        selector = _text(body["objc_selector"], f"{where}.objc_selector")
        if not _SELECTOR.fullmatch(selector):
            raise TriplConfigError(
                f"{where}.objc_selector: {selector!r} is not a selector with arguments, "
                "e.g. 'trackWithCategory:action:label:'."
            )
    if body.get("receiver") is not None:
        if selector is None:
            raise TriplConfigError(f"{where}.receiver: only applies to an objc_selector.")
        receiver = _regex(body["receiver"], f"{where}.receiver")
    args: dict[str, str | None] | None = None
    if body.get("args") is not None:
        args = {
            str(label): _target(value, f"{where}.args.{label}")
            for label, value in _mapping(body["args"], f"{where}.args").items()
        }
    positional = [
        _target(value, f"{where}.positional[{number}]")
        for number, value in enumerate(_list(body.get("positional"), f"{where}.positional"))
    ]
    shorthands: dict[str, str | None] = {}
    for shorthand, target in (("name_arg", NAME), ("properties_arg", PROPERTIES)):
        value = body.get(shorthand)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int | str):
            raise TriplConfigError(
                f"{where}.{shorthand}: an argument position (0, 1, …) or label, got {value!r}."
            )
        if isinstance(value, int):
            if value < 0:
                raise TriplConfigError(f"{where}.{shorthand}: a position is 0 or greater.")
            positional.extend([None] * (value + 1 - len(positional)))
            positional[value] = target
        else:
            shorthands[value] = target
    chain = {
        str(method): _target(value, f"{where}.chain.{method}")
        for method, value in _mapping(body.get("chain") or {}, f"{where}.chain").items()
    }
    object_arg = body.get("object_arg")
    if object_arg is not None and (
        isinstance(object_arg, bool) or not isinstance(object_arg, int) or object_arg < 0
    ):
        raise TriplConfigError(f"{where}.object_arg: an argument position (0, 1, …).")
    return CallSpec(
        where=where,
        function=function,
        pattern=pattern,
        objc_selector=selector,
        receiver=receiver,
        args=args,
        positional=tuple(positional),
        shorthands=shorthands,
        chain=chain,
        object_arg=object_arg,
        languages=_languages(body.get("languages"), where),
        labels=_labels(body, selector, where),
        fixed=_fixed(body.get("set"), f"{where}.set"),
        composed=_composed(body.get("compose"), f"{where}.compose", selector, object_arg),
    )


def _fixed(raw: Any, where: str) -> dict[str, str]:
    """``set``: target -> the one string every matched call sends for it."""
    if raw is None:
        return {}
    fixed: dict[str, str] = {}
    for key, value in _mapping(raw, where).items():
        target = _given_target(key, where, "set")
        if not isinstance(value, str):
            hint = 'quote it, e.g. "1"' if isinstance(value, bool | int | float) else "one string"
            raise TriplConfigError(
                f"{where}.{key}: expected a string, got {type(value).__name__} {value!r}; {hint}."
            )
        fixed[target] = value
    return fixed


def _composed(
    raw: Any, where: str, selector: str | None, object_arg: int | None
) -> dict[str, Template]:
    """``compose``: target -> a template of the arguments it is built from."""
    if raw is None:
        return {}
    composed: dict[str, Template] = {}
    for key, value in _mapping(raw, where).items():
        target = _given_target(key, where, "build")
        if not isinstance(value, str) or not value:
            raise TriplConfigError(
                f'{where}.{key}: expected a template string such as "{{screen}}/{{id}}", '
                f"got {value!r}."
            )
        composed[target] = parse_template(
            value, f"{where}.{key}", selector=selector, object_arg=object_arg
        )
    return composed


def _given_target(key: Any, where: str, verb: str) -> str:
    """A ``set`` or ``compose`` key: a target that takes one string."""
    target = _target(key, f"{where}.{key}")
    if target is None or target in _GIVEN_REFUSED:
        raise TriplConfigError(
            f"{where}.{key}: `{where.rsplit('.', 1)[-1]}` gives a plan field (or `name`) "
            f"one value; {key!r} is not one it can {verb}."
        )
    return target


def _plain_target(target: str) -> str:
    """``field:category`` is ``category``; ``field:name`` stays, as it is no event name."""
    name = target.removeprefix(FIELD_PREFIX)
    return target if name in RESERVED_TARGETS else name


def check_given(spec: CallSpec, event_type: EventTypeSpec) -> None:
    """A target ``set`` or ``compose`` gives comes from nowhere else (exit 2).

    Not from an argument, not from the other key, and not from a second key
    of its own. Compared after the event type's ``field_map``, which can lead
    two targets to one field, and with ``name:iglu`` as ``name``: both write
    the event name.
    """
    if not (spec.fixed or spec.composed):
        return

    def field_of(target: str) -> str:
        resolved = event_type.resolve_target(target)
        return NAME if resolved == NAME_IGLU else _plain_target(resolved)

    mapped = {field_of(target): target for target in spec.mapped_targets()}
    fixed = {field_of(target): target for target in spec.fixed}
    for key, given in (("set", spec.fixed), ("compose", spec.composed)):
        seen: dict[str, str] = {}
        for target in given:
            first = seen.setdefault(field_of(target), target)
            if first != target:
                raise TriplConfigError(
                    f"{spec.where}.{key}.{target}: {target!r} and {first!r} are one field "
                    f"({field_of(target)!r}, after the event type's field_map); `{key}` "
                    "gives a field once."
                )
            written = mapped.get(field_of(target))
            if written is not None:
                raise TriplConfigError(
                    f"{spec.where}.{key}.{target}: {target!r} is also mapped from an argument "
                    f"(to {written!r}); a field comes from `{key}` or from an argument, "
                    "not both."
                )
            if key == "compose" and field_of(target) in fixed:
                set_target = fixed[field_of(target)]
                raise TriplConfigError(
                    f"{spec.where}.compose.{target}: {target!r} is also given by `set` "
                    f"({set_target}: {spec.fixed[set_target]!r}); give it one value or build "
                    "it, not both."
                )


def _labels(body: Mapping[str, Any], selector: str | None, where: str) -> tuple[str, ...]:
    """``labels``: argument labels a call must carry to match the spec."""
    if "labels" not in body:
        return ()
    raw = body["labels"]
    if raw is None or raw == []:
        raise TriplConfigError(
            f"{where}.labels: name at least one argument label, e.g. [eventName], "
            "or drop the key to match the call whatever its labels."
        )
    labels: list[str] = []
    for number, label in enumerate(_names(raw, f"{where}.labels")):
        if not _LABEL.fullmatch(label):
            raise TriplConfigError(
                f"{where}.labels[{number}]: {label!r} is not an argument label; give the "
                "label as written before the colon (Swift, Objective-C) or the "
                "`=` (Kotlin), e.g. eventName."
            )
        if label == "_":
            raise TriplConfigError(
                f"{where}.labels[{number}]: '_' is not an argument label; an unlabelled "
                "argument has no label to list, so the spec would match no call. Give "
                "the labelled overload its labels and leave the other spec without."
            )
        if label in labels:
            raise TriplConfigError(f"{where}.labels: {label!r} is listed twice.")
        labels.append(label)
    if selector is not None:
        parts = selector.rstrip(":").split(":")
        missing = [label for label in labels if label not in parts]
        if missing:
            raise TriplConfigError(
                f"{where}.labels: {', '.join(repr(label) for label in missing)} "
                f"{'is' if len(missing) == 1 else 'are'} not a part of the selector "
                f"{selector!r} (its parts are {', '.join(parts)}), so the spec would "
                "match no call."
            )
    return tuple(labels)


# --- the codegen blocks ---------------------------------------------------------
def parse_codegen_defaults(raw: Any, where: str, *, base: Path) -> CodegenDefaults:
    if raw is None:
        return CodegenDefaults()
    body = _mapping(raw, where)
    _known(body, _CODEGEN_TOP_KEYS, where)
    out: dict[str, Path] = {}
    out_root: Path | None = None
    if isinstance(body.get("out"), dict):
        for language, directory in _mapping(body["out"], f"{where}.out").items():
            name = _codegen_language(language, f"{where}.out")
            out[name] = base / _text(directory, f"{where}.out.{language}")
    elif body.get("out") is not None:
        out_root = base / _text(body["out"], f"{where}.out")
    package = body.get("kotlin_package")
    if package is not None:
        package = _text(package, f"{where}.kotlin_package")
        if not _KOTLIN_PACKAGE.fullmatch(package):
            raise TriplConfigError(
                f"{where}.kotlin_package: {package!r} is not a package name, "
                "e.g. com.example.tracking."
            )
    return CodegenDefaults(
        out=out,
        out_root=out_root,
        languages=_codegen_languages(body.get("languages"), f"{where}.languages"),
        kotlin_package=package,
        vars=parse_vars(body.get("vars"), f"{where}.vars"),
    )


def parse_codegen(raw: Any, where: str, *, calls: list[CallSpec], base: Path) -> CodegenSpec:
    body = _mapping(raw if raw is not None else {}, where)
    _known(body, _CODEGEN_KEYS, where)
    style = body.get("style")
    if style is not None:
        style = _text(style, f"{where}.style")
        if style not in STYLES:
            raise TriplConfigError(f"{where}.style: {style!r} is not one of {', '.join(STYLES)}.")
    languages = _codegen_languages(body.get("languages"), f"{where}.languages")
    transport: dict[str, Transport] = {}
    for language, spec in _mapping(body.get("transport") or {}, f"{where}.transport").items():
        name = _codegen_language(language, f"{where}.transport")
        transport[name] = parse_transport(spec, f"{where}.transport.{language}", name, calls)
    type_names: dict[str, str] = {}
    for key, value in _mapping(body.get("type_names") or {}, f"{where}.type_names").items():
        text = _text(value, f"{where}.type_names.{key}")
        if not _TYPE_NAME.fullmatch(text):
            raise TriplConfigError(f"{where}.type_names.{key}: {text!r} is not an identifier.")
        type_names[str(key)] = text
    templates: dict[str, Path] = {}
    template = body.get("template")
    if isinstance(template, dict):
        for language, path in template.items():
            name = _codegen_language(language, f"{where}.template")
            templates[name] = base / _text(path, f"{where}.template.{language}")
    elif template is not None:
        if len(languages) != 1:
            raise TriplConfigError(
                f"{where}.template: a single template needs exactly one entry in `languages:`; "
                "otherwise give one per language, e.g. {swift: path, ts: path}."
            )
        templates[languages[0]] = base / _text(template, f"{where}.template")
    schema = body.get("schema")
    return CodegenSpec(
        style=style,
        languages=languages,
        transport=transport,
        type_names=type_names,
        templates=templates,
        schema=_text(schema, f"{where}.schema") if schema is not None else None,
        vars=parse_vars(body.get("vars"), f"{where}.vars"),
        files=parse_files(body.get("files"), f"{where}.files", base=base),
    )


def parse_vars(raw: Any, where: str) -> dict[str, str]:
    """``vars``: a flat map of identifier -> string, handed to templates as ``vars``."""
    if raw is None:
        return {}
    found: dict[str, str] = {}
    for key, value in _mapping(raw, where).items():
        name = str(key)
        if not _VAR_NAME.fullmatch(name):
            raise TriplConfigError(
                f"{where}: {name!r} is not a variable name; use letters, digits and _ "
                "(a template reads it as {{vars.NAME}})."
            )
        if not isinstance(value, str):
            scalar = isinstance(value, bool | int | float)
            hint = 'quote it, e.g. "1.0"' if scalar else "a var is one string"
            raise TriplConfigError(
                f"{where}.{name}: expected a string, got {type(value).__name__} {value!r}; {hint}."
            )
        found[name] = value
    return found


def parse_files(raw: Any, where: str, *, base: Path) -> tuple[ExtraFile, ...]:
    """``files``: extra files per event type, each ``{language, template, file, each}``."""
    files: list[ExtraFile] = []
    seen: dict[tuple[str, str], str] = {}
    for number, item in enumerate(_list(raw, where)):
        item_where = f"{where}[{number}]"
        body = _mapping(item, item_where)
        _known(body, _FILE_KEYS, item_where)
        for key in ("language", "template", "file"):
            if body.get(key) is None:
                raise TriplConfigError(f"{item_where}: needs `{key}:`.")
        language = _codegen_language(body["language"], f"{item_where}.language")
        name = _text(body["file"], f"{item_where}.file")
        check_file_name(name, language, f"{item_where}.file")
        each = body.get("each")
        if each is not None:
            each = _text(each, f"{item_where}.each")
            if each not in FILE_EACH:
                raise TriplConfigError(
                    f"{item_where}.each: {each!r} is not one of {', '.join(FILE_EACH)}."
                )
            if not _TAG.search(name):
                raise TriplConfigError(
                    f"{item_where}.file: with `each`, the name needs a {{{{…}}}} tag "
                    "(e.g. {{names.pascal}}) so every item gets its own file."
                )
        seen_key = (language, name.casefold())
        if seen_key in seen:
            raise TriplConfigError(
                f"{item_where}.file: {name!r} is already written by {seen[seen_key]}; "
                "give every file its own name."
            )
        seen[seen_key] = f"files[{number}]"
        files.append(
            ExtraFile(
                where=item_where,
                language=language,
                template=base / _text(body["template"], f"{item_where}.template"),
                file=name,
                each=each,
            )
        )
    return tuple(files)


def check_file_name(name: str, language: str, where: str) -> None:
    """A generated file name: a bare name in the output directory, with the
    language's extension. ``{{…}}`` tags are checked by what surrounds them here
    and again, rendered, by ``tripl codegen``."""
    literal = _TAG.sub("x", name)
    extension = "." + CODEGEN_EXTENSIONS[language]
    problem = None
    if any(char in literal for char in "/\\:\x00") or literal in (".", ".."):
        problem = "must be a file name, without a directory"
    elif literal.startswith("."):
        problem = "must not start with '.'"
    elif not literal.endswith(extension) or len(literal) <= len(extension):
        problem = f"must end in {extension} for {language}"
    if problem is not None:
        raise TriplConfigError(f"{where}: {name!r} {problem}.")


def parse_transport(raw: Any, where: str, language: str, calls: list[CallSpec]) -> Transport:
    """A bare function reuses the matching ``calls`` entry's argument mapping."""
    import_line: str | None = None
    if isinstance(raw, str):
        function = _text(raw, where)
        spec = _matching_call(function, language, calls)
        if spec is None:
            return Transport(function=function)
    else:
        body = dict(_mapping(raw, where))
        _known(body, _TRANSPORT_KEYS, where)
        if body.get("import") is not None:
            import_line = _text(body.pop("import"), f"{where}.import")
            if "\n" in import_line:
                raise TriplConfigError(f"{where}.import: one line, please.")
        if body.get("function") is None:
            raise TriplConfigError(f"{where}: needs `function:` (the call to forward to).")
        function = _text(body["function"], f"{where}.function")
        spec = parse_call(body, where)
        if not (spec.args or spec.shorthands or spec.positional):
            spec = _matching_call(function, language, calls) or spec
    return Transport(
        function=function,
        positional=spec.positional,
        labelled=tuple(
            (str(label), target)
            for label, target in {**(spec.args or {}), **spec.shorthands}.items()
        ),
        object_arg=spec.object_arg,
        import_line=import_line,
    )


def _matching_call(function: str, language: str, calls: list[CallSpec]) -> CallSpec | None:
    wanted = _plain_callee(function)
    for spec in calls:
        if spec.function is None or _plain_callee(spec.function) != wanted:
            continue
        if spec.languages and language not in spec.languages:
            continue
        return spec
    return None


def _codegen_language(value: Any, where: str) -> str:
    name = LANGUAGE_ALIASES.get(str(value).lower())
    if name is None or name not in CODEGEN_LANGUAGES:
        raise TriplConfigError(
            f"{where}: {value!r} is not a codegen language; use {', '.join(CODEGEN_LANGUAGES)}."
        )
    return name


def _codegen_languages(value: Any, where: str) -> tuple[str, ...]:
    found: list[str] = []
    for item in _names(value, where):
        name = _codegen_language(item, where)
        if name not in found:
            found.append(name)
    return tuple(found)


# --- small validators ----------------------------------------------------------
def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TriplConfigError(f"{where}: expected a mapping, got {type(value).__name__}.")
    return value


def _list(value: Any, where: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise TriplConfigError(f"{where}: expected a list, got {type(value).__name__}.")
    return value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TriplConfigError(f"{where}: expected a non-empty string, got {value!r}.")
    return value.strip()


def _names(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [_text(value, where)]
    return [_text(item, f"{where}[{n}]") for n, item in enumerate(_list(value, where))]


def _target(value: Any, where: str) -> str | None:
    if value is None:
        return None
    target = _text(value, where)
    if target.startswith(FIELD_PREFIX):
        name = target[len(FIELD_PREFIX) :].strip()
        if not name:
            raise TriplConfigError(f"{where}: 'field:' needs a field name after it.")
        return FIELD_PREFIX + name
    if ":" in target and target not in RESERVED_TARGETS:
        raise TriplConfigError(
            f"{where}: {target!r} is not a target. Use a plan field name, "
            f"{', '.join(sorted(RESERVED_TARGETS))}, or field:<name>."
        )
    return target


def _regex(value: Any, where: str) -> re.Pattern[str]:
    text = _text(value, where)
    try:
        return re.compile(text)
    except re.error as exc:
        raise TriplConfigError(f"{where}: {text!r} is not a valid regex: {exc}.") from None


def _languages(value: Any, where: str) -> frozenset[str]:
    found: set[str] = set()
    for name in _names(value, f"{where}.languages"):
        language = LANGUAGE_ALIASES.get(name.lower())
        if language is None:
            raise TriplConfigError(
                f"{where}.languages: {name!r} is not one of {', '.join(sorted(LANGUAGE_ALIASES))}."
            )
        found.add(language)
    return frozenset(found)


def _known(body: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(str(key) for key in body if key not in allowed)
    if unknown:
        raise TriplConfigError(
            f"{where}: unknown key(s) {', '.join(unknown)}; "
            f"expected any of {', '.join(sorted(allowed))}."
        )
