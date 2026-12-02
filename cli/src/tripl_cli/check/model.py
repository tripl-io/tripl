"""The values ``tripl check`` passes between scanning, validating and rendering."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from tripl_cli.model import JsonDict, Run

if TYPE_CHECKING:
    from tripl_cli.check.coverage import Coverage
    from tripl_cli.check.summary import ChangeSummary
    from tripl_cli.plan_branch_pattern import PatternMatch

MODE_STATIC = "static"
MODE_PAYLOADS = "payloads"

# The path a payload read from standard input reports as its origin.
STDIN_LABEL = "<stdin>"

STATUS_OK = "ok"
STATUS_WARNING = "warning"
STATUS_ERROR = "error"
# A call whose name and every field are unknowable at scan time. Nothing was
# sent for it; `--strict` turns it into a warning.
STATUS_DYNAMIC = "dynamic"

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

# Raised locally, never by the validator.
CODE_DYNAMIC_VALUE = "dynamic_value"
# Raised locally: a value over the validator's size limits, sent as null.
CODE_OVERSIZE_VALUE = "oversize_value"
# Raised locally: the route answered nothing for an item that was sent. Never
# suppressible, because nothing was decided about the call.
CODE_NO_VERDICT = "no_verdict"
# Raised locally by the plan-independent lint (``lint.py``), only when the check
# config has a ``lint:`` section: a name or key with a non-ASCII character,
# whitespace or a quote; a name or key that does not match the configured
# pattern; a name or key read from a constant that holds the same value as
# another constant of the same object.
CODE_NAME_CHARACTERS = "name_characters"
CODE_NAME_PATTERN = "name_pattern"
CODE_DUPLICATE_CONSTANT = "duplicate_constant"
LINT_CODES: tuple[str, ...] = (CODE_NAME_CHARACTERS, CODE_NAME_PATTERN, CODE_DUPLICATE_CONSTANT)

# Why a ``tripl-check-ignore`` marker suppresses nothing (``check/suppress.py``):
# it names no code, names a rule that cannot be read after a code's ``@``,
# names ``no_verdict``, or gives no reason.
MARKER_NO_CODES = "no_codes"
MARKER_BAD_RULE = "bad_rule"
MARKER_NOT_SUPPRESSIBLE = "not_suppressible"
MARKER_NO_REASON = "no_reason"
# The two codes a report gives a marker it lists (SARIF rules, Code Quality
# check names): one that suppresses nothing, and a valid one that matched no finding.
CODE_INVALID_SUPPRESSION = "invalid_suppression"
CODE_UNUSED_SUPPRESSION = "unused_suppression"

# Where a gated run's change comes from (``--new-from-rev`` or ``--new-from-patch``).
GATE_REV = "rev"
GATE_PATCH = "patch"
# Why a finding at a call the change left alone is still new: the plan branch
# the run validates against has it, and main does not (or not as severe).
CAUSE_PLAN_BRANCH = "plan_branch"

# Why the scan could not read a value, as ``tripl check --list`` reports it: a
# hint for whoever writes the check config, never a verdict (nothing sent or
# decided depends on one). The evaluator's codes come first (``values.py``
# explains each branch), the listing's own after them (``inventory.py``): it
# refines a ``variable`` from the function the call sits in, and says why a
# dynamic target with no dynamic value has nothing readable.
REASON_VARIABLE = "variable"
REASON_UNKNOWN_CONSTANT = "unknown_constant"
REASON_AMBIGUOUS_CONSTANT = "ambiguous_constant"
REASON_FORMAT = "format"
REASON_FUNCTION = "function"
REASON_CONDITIONAL = "conditional"
REASON_CONCATENATION = "concatenation"
REASON_EXPRESSION = "expression"
REASON_PARAMETER = "parameter"
REASON_PARAMETER_PROPERTY = "parameter_property"
REASON_LOCAL = "local"
REASON_NOT_PASSED = "not_passed"
REASON_WRONG_SHAPE = "wrong_shape"
REASON_CODES: tuple[str, ...] = (
    REASON_VARIABLE,
    REASON_UNKNOWN_CONSTANT,
    REASON_AMBIGUOUS_CONSTANT,
    REASON_FORMAT,
    REASON_FUNCTION,
    REASON_CONDITIONAL,
    REASON_CONCATENATION,
    REASON_EXPRESSION,
    REASON_PARAMETER,
    REASON_PARAMETER_PROPERTY,
    REASON_LOCAL,
    REASON_NOT_PASSED,
    REASON_WRONG_SHAPE,
)

# Why ``--list`` counts a call no spec matches as one that looks like tracking,
# strongest first: it passes an event-name constant, its name says so, or a
# tracking vendor's receiver calls a tracking verb.
SIGNAL_CONSTANT = "constant"
SIGNAL_NAME = "name"
SIGNAL_RECEIVER = "receiver"
SIGNALS: tuple[str, ...] = (SIGNAL_CONSTANT, SIGNAL_NAME, SIGNAL_RECEIVER)


@dataclass(frozen=True)
class Origin:
    """Where an item came from: a call site (``column`` set) or a payload line."""

    path: str
    line: int
    column: int | None = None
    end_line: int | None = None
    end_column: int | None = None
    # The callee or selector for a call site; empty for a payload.
    snippet: str = ""


# What one entry of a marker's brackets waives: ``(code, field, rule)``. The
# field is None to waive the code on any field; the rule is None to waive it
# whichever rule raised it, and otherwise names the one policy rule waived.
Target = tuple[str, str | None, str | None]


@dataclass(frozen=True)
class Suppression:
    """A valid ``tripl-check-ignore`` marker, as attached to the calls it covers.

    ``path``, ``line`` and ``column`` are where the marker's keyword is (the
    marker's identity in the run); each target is a ``(code, field, rule)``
    triple (``Target``).
    """

    path: str
    line: int
    column: int
    targets: tuple[Target, ...]
    reason: str

    def covers(self, finding: CheckFinding) -> bool:
        if finding.code == CODE_NO_VERDICT:
            return False
        return any(
            code == finding.code
            and (field is None or field == finding.field)
            and (rule is None or rule == finding.rule)
            for code, field, rule in self.targets
        )


@dataclass(frozen=True)
class Marker:
    """A ``tripl-check-ignore`` comment the scan read, valid or not.

    ``text`` is the marker as written, from its keyword to the end of its
    comment line, with each run of whitespace made one space. ``problem`` is
    one of the ``MARKER_*`` codes for a marker that suppresses nothing, else None.
    """

    path: str
    line: int
    column: int
    text: str
    targets: tuple[Target, ...]
    reason: str | None
    problem: str | None = None

    def suppression(self) -> Suppression | None:
        if self.problem is not None or self.reason is None:
            return None
        return Suppression(self.path, self.line, self.column, self.targets, self.reason)


@dataclass(frozen=True)
class MarkerState:
    """A marker after the run: ``used`` when it suppressed at least one finding."""

    marker: Marker
    used: bool

    @property
    def code(self) -> str | None:
        """The code a report lists this marker under; None for one that did its job."""
        if self.marker.problem is not None:
            return CODE_INVALID_SUPPRESSION
        return None if self.used else CODE_UNUSED_SUPPRESSION


@dataclass(frozen=True)
class ConstantUse:
    """A named constant a call read its event name or a dictionary key from.

    ``path`` is the constant's qualified name (``Events.BUTTON_A``) and
    ``value`` the string it holds; ``key`` is the key it gave, None for the
    event name; ``source`` is the file that declares it. The lint (``lint.py``)
    reads these; nothing else does.
    """

    path: tuple[str, ...]
    value: str
    key: str | None = None
    source: str = ""


@dataclass(frozen=True)
class CheckItem:
    """One thing to validate. ``wire`` is the request item, minus its ``ref``."""

    origin: Origin
    event_type: str | None
    name: str | None
    fields: Mapping[str, str | None]
    properties: Mapping[str, Any] | None
    complete: bool
    # Targets whose value could not be known statically (names, field names).
    dynamic: tuple[str, ...] = ()
    # False when nothing about the call is known: it is reported, never sent.
    sendable: bool = True
    # Findings the CLI raised before sending (a value over the route's limits).
    # Never on the wire.
    notes: tuple[CheckFinding, ...] = ()
    # The markers covering the call this item came from. Outside equality and
    # never on the wire, so identical items are still sent once and keep their
    # fingerprints.
    suppressions: tuple[Suppression, ...] = field(default=(), compare=False)
    # The constants the call read its name and its dictionary keys from (a
    # call site only). Outside equality and never on the wire, like the markers.
    constants: tuple[ConstantUse, ...] = field(default=(), compare=False)

    def wire(self) -> JsonDict:
        return {
            "event_type": self.event_type,
            "name": self.name,
            "fields": dict(self.fields),
            "properties": None if self.properties is None else dict(self.properties),
            "complete": self.complete,
        }


@dataclass(frozen=True)
class CheckFinding:
    code: str
    severity: str
    message: str
    field: str | None = None
    # The rule that raised the finding, as the validator names it
    # (``naming.event``); None for a code that is its own rule. A workspace
    # policy raises every violation under one code, so the rule is what tells
    # two of them apart.
    rule: str | None = None
    # The marker that waives this finding; the finding is still reported.
    suppression: Suppression | None = None
    # Under a gate (``--new-from-rev``/``--new-from-patch``): whether the
    # change brought this finding in; None with no gate. ``cause`` says why
    # one at a call the change left alone is new anyway (``CAUSE_PLAN_BRANCH``).
    in_change: bool | None = None
    cause: str | None = None
    # Under a baseline (``--baseline``, ``--write-baseline``): whether the
    # baseline file holds this finding, so it does not fail the run; None
    # with no baseline.
    baselined: bool | None = None

    @property
    def label(self) -> str:
        """The code as a marker names it: ``policy_violation@naming.event``, or the bare code.

        A rule holding a character a marker cannot (``suppress.py``'s grammar)
        is printed all the same, for the reader; only the bare code waives it.
        """
        return self.code if self.rule is None else f"{self.code}@{self.rule}"


def severe(finding: CheckFinding, strict: bool) -> bool:
    """Whether ``finding`` is of a severity that fails a run: an error, or anything under strict."""
    return finding.severity == SEVERITY_ERROR or (
        strict and finding.severity in (SEVERITY_WARNING, SEVERITY_INFO)
    )


def finding_fails(finding: CheckFinding, strict: bool, *, gated: bool = True) -> bool:
    """Whether ``finding`` fails the run on its own: severe, not suppressed, and new.

    New is the gate's call (``in_change``) and the baseline's (``baselined``),
    both at once: a finding new in the change that the baseline holds does not
    fail, nor does one the change did not bring in. With neither, every finding
    is new. ``no_verdict`` is new whatever the gate says, and no baseline holds
    one: nothing was decided about the call. ``gated`` False asks the question
    with the gate and the baseline left out, as JUnit does.
    """
    if not severe(finding, strict) or finding.suppression is not None:
        return False
    if not gated:
        return True
    in_change = finding.in_change is not False or finding.code == CODE_NO_VERDICT
    return in_change and not finding.baselined


@dataclass(frozen=True)
class CheckResult:
    item: CheckItem
    status: str
    findings: tuple[CheckFinding, ...] = ()
    event_id: str | None = None
    identity: str | None = None
    # Under a gate: whether the change made this item new or changed (the call
    # is new, edited, or resolves to other values than at the base); None with
    # no gate. A finding of an unchanged item can still be new (``cause``).
    in_change: bool | None = None


@dataclass(frozen=True)
class PlanBranchComparison:
    """The gate's second look, for a run against a plan branch.

    ``compared`` unchanged items had a finding that would fail the run, and
    were validated against main too; ``caused`` of their findings main does not
    have (or has less severe), so the branch brought them in.
    """

    compared: int
    caused: int


@dataclass(frozen=True)
class GateInfo:
    """What a gated run compared against: the base and the change, as ``gate.py`` read them.

    ``source`` is ``GATE_REV`` or ``GATE_PATCH``; ``rev`` is the ``REF`` as
    given and ``base`` the commit it named; ``patch`` the file (``-`` for
    stdin). ``files`` counts the files the diff changes; ``paths`` are those
    the scan reads, relative to the check root as origins are, at their new
    path; ``unreconstructable`` the ones the diff did not fit, and each
    submodule it moved (ending in ``/``), each counted as changed throughout;
    ``unmapped`` the paths the diff names that the checkout does not have,
    which make every item count as changed; ``untracked`` the scanned files
    git does not track, each new as a whole. ``whole`` says every item counts
    as changed because the diff cannot be read against this tree file by file
    (``gate.Marking.whole``): every scanned file is then in the change.
    """

    source: str
    files: int
    paths: frozenset[str] = frozenset()
    unreconstructable: tuple[str, ...] = ()
    unmapped: tuple[str, ...] = ()
    untracked: tuple[str, ...] = ()
    rev: str | None = None
    base: str | None = None
    patch: str | None = None
    plan_branch: PlanBranchComparison | None = None
    whole: bool = False

    def touches(self, path: str) -> bool:
        """Whether the change touches ``path``, a scanned file relative to the check root."""
        return self.whole or path in self.paths


# What a run does with its baseline file: compare with it (``--baseline``),
# also drop from it what the run no longer has (``--prune-baseline``), or
# write it afresh (``--write-baseline``).
BASELINE_CHECK = "check"
BASELINE_PRUNE = "prune"
BASELINE_WRITE = "write"


@dataclass(frozen=True)
class BaselineInfo:
    """What a run with a baseline read or wrote, as ``baseline.py`` matched it.

    ``path`` is the file as given; ``action`` one of ``BASELINE_*``.
    ``entries`` and ``findings`` count the file's entries and the findings
    they hold (their counts summed): as read, or as written. ``stale``
    counts the findings the file holds that this run did not have. Under
    ``--prune-baseline``, ``pruned`` counts the findings dropped from the file
    (0 when there were none), or ``not_pruned`` says why it was left alone.
    """

    path: str
    action: str
    entries: int
    findings: int
    stale: int = 0
    pruned: int | None = None
    not_pruned: str | None = None


@dataclass(frozen=True)
class SkippedFile:
    """A file the static scan was configured to read and did not."""

    path: str
    # ``too_large`` (over the scanner's size cap) or ``unreadable``.
    reason: str


SKIP_TOO_LARGE = "too_large"
SKIP_UNREADABLE = "unreadable"


@dataclass(frozen=True)
class PlanPin:
    """The stored plan revision that judged a pinned run, as the instance named it."""

    revision: str
    plan_hash: str | None = None
    created_at: str | None = None


# Why a plan-branch run was judged against the branch as it stands rather than
# merged with main: the instance's own reasons (``main``, ``branch_ended``,
# ``no_base``, ``incomplete_base``, ``update_blocked``), and the CLI's when the
# instance is older than the merge.
MERGE_SERVER_TOO_OLD = "server_too_old"
MERGE_BRANCH_ENDED = "branch_ended"


@dataclass(frozen=True)
class MergeConflict:
    """A field the plan branch and main both changed since the branch opened.

    As the instance named it (``plan.merged_with_main.conflicts``): ``field`` is
    the field, or ``@presence`` when one side deleted the entity and the other
    changed it; ``kind`` is ``changed_on_both``, ``added_on_both``,
    ``presence`` or ``identity_clash``; ``taken`` the side the merged plan holds
    (``branch``; ``main`` for a choice stored on the branch, or an event's
    status the merge keeps as main's; ``both`` for an identity clash);
    ``affects_check`` whether the field can change a verdict.
    """

    entity_type: str
    name: str
    label: str
    field: str
    kind: str
    taken: str
    parent: str | None = None
    stored_choice: bool = False
    affects_check: bool = True


@dataclass(frozen=True)
class MergedWithMain:
    """Whether a plan-branch run was judged against the branch merged into current main.

    ``used`` false: against the branch as it stands, and ``unavailable`` says
    why (``MERGE_*`` or the instance's reason; ``message`` is the instance's
    wording, when it gave one). ``behind_main``: main changed since the branch
    opened, ``None`` where unknown. ``main_changed`` is set when the batches of
    one run were judged against different versions of main.
    """

    used: bool
    unavailable: str | None = None
    message: str | None = None
    behind_main: bool | None = None
    conflicts: tuple[MergeConflict, ...] = ()
    main_changed: bool = False


@dataclass(frozen=True)
class UploadOutcome:
    """What ``--upload`` did with the run: ``check --json``'s ``upload`` key.

    ``ok`` is whether tripl recorded it; ``error`` says why not, else None.
    ``run_id`` and ``current`` come from tripl's answer and are None when
    nothing was recorded: ``current`` is whether the run became what "used in
    code" shows. The rest is what was sent.
    """

    ok: bool
    error: str | None
    run_id: str | None
    current: bool | None
    repository: str
    check_root: str
    commit_sha: str
    ref: str
    default_branch: str | None
    merge_request: bool
    calls: int


@dataclass(frozen=True)
class CheckReport:
    run: Run
    project: str
    mode: str
    strict: bool
    results: tuple[CheckResult, ...]
    branch_id: str | None = None
    branch_name: str | None = None
    # The working plan branch the run asked for and that branch's review status
    # (None when no branch has the name). Both None when none was asked for.
    # ``branch_id`` None with ``branch_requested`` set: the run fell back to main.
    branch_requested: str | None = None
    branch_status: str | None = None
    # Set when a plan branch pattern made ``branch_requested`` out of a longer name.
    branch_pattern: PatternMatch | None = None
    # Set when the run validated calls against a working plan branch: whether
    # the instance merged it with current main first (``check/merged.py``).
    merged_with_main: MergedWithMain | None = None
    config_path: str | None = None
    files_scanned: int = 0
    meta: Mapping[str, Any] = field(default_factory=dict)
    # ``Origin.path`` -> the same file relative to the repository root, for the
    # formats a CI system resolves against its checkout (Code Quality, JUnit).
    # A path missing here is used as it is.
    repo_paths: Mapping[str, str] = field(default_factory=dict)
    skipped: tuple[SkippedFile, ...] = ()
    # Every ``tripl-check-ignore`` marker in the scanned files, in scan order.
    # Empty in payload mode, which reads no source.
    markers: tuple[MarkerState, ...] = ()
    # Set when the run was gated on a change; each result and finding then
    # carries ``in_change``.
    gate: GateInfo | None = None
    # Set when the run had a baseline; each finding then carries ``baselined``.
    baseline: BaselineInfo | None = None
    # Set with ``--coverage``: the planned events no call of this run sends.
    coverage: Coverage | None = None
    # Set under a gate when a Markdown summary was asked for and the base tree
    # could be rebuilt: the events the change adds, removes or changes.
    changes: ChangeSummary | None = None
    # Set when the run was pinned to a plan revision (``--revision``, or
    # ``revision:`` in the check config); None for the live plan.
    plan: PlanPin | None = None
    # Set with ``--upload``: whether tripl recorded the run, and as what.
    upload: UploadOutcome | None = None
    # ``--strict-suppressions``: a marker that is malformed, or that waived
    # nothing, fails the run (``failing_markers``).
    strict_suppressions: bool = False

    def repo_path(self, origin: Origin) -> str:
        return self.repo_file(origin.path)

    def repo_file(self, path: str) -> str:
        return self.repo_paths.get(path, path)

    def count(self, status: str) -> int:
        return sum(1 for result in self.results if result.status == status)

    @property
    def errors(self) -> int:
        return self.count(STATUS_ERROR)

    @property
    def warnings(self) -> int:
        return self.count(STATUS_WARNING)

    @property
    def suppressed(self) -> int:
        """How many findings a marker waives, across every result."""
        return sum(
            1
            for result in self.results
            for finding in result.findings
            if finding.suppression is not None
        )

    def fails(self, result: CheckResult) -> bool:
        """Whether ``result`` makes the run exit 1.

        Its status must fail (an error, or a warning under ``--strict``), and
        one finding behind that must fail on its own (``finding_fails``): a
        result whose severe findings are all suppressed passes, and so, under
        a gate, does one whose severe findings are none of them new, and under
        a baseline one whose severe findings the baseline all holds. One with
        no severe finding at all (a reply whose status and findings disagree)
        fails on its status alone, under a gate only when its item changed;
        so with no marker and no gate this is exactly the status rule.
        """
        return self._fails(result, gated=True)

    def verdict_fails(self, result: CheckResult) -> bool:
        """``fails`` with the gate and the baseline left out: what the plan and the markers say.

        JUnit's rule, so its cases read the same with and without a gate.
        """
        return self._fails(result, gated=False)

    def _fails(self, result: CheckResult, *, gated: bool) -> bool:
        if not (result.status == STATUS_ERROR or (self.strict and result.status == STATUS_WARNING)):
            return False
        weighed = [finding for finding in result.findings if severe(finding, self.strict)]
        if not weighed:
            return not gated or result.in_change is not False
        return any(finding_fails(finding, self.strict, gated=gated) for finding in weighed)

    @property
    def failing_markers(self) -> tuple[MarkerState, ...]:
        """The markers that fail the run on their own; empty without ``--strict-suppressions``.

        A malformed marker fails, and so does a valid one that waived nothing.
        Under a gate, only in a file the change touches, the scope the listing
        names marker problems in: a change is not failed for a comment it did
        not write.

        A valid marker is unused only for THIS run, so one the run had no way
        to use is left alone: a marker on a call that was not judged (it got
        no verdict, or nothing about it could be sent), and, when the run is
        not ``--strict``, one that names ``dynamic_value``: neither the CLI nor
        the validator raises that finding outside a ``--strict`` run.
        """
        if not self.strict_suppressions:
            return ()
        unjudged = {
            (suppression.path, suppression.line, suppression.column)
            for result in self.results
            if not result.item.sendable
            or any(finding.code == CODE_NO_VERDICT for finding in result.findings)
            for suppression in result.item.suppressions
        }
        failing: list[MarkerState] = []
        for state in self.markers:
            marker = state.marker
            if state.code is None:
                continue
            if self.gate is not None and not self.gate.touches(marker.path):
                continue
            if state.code == CODE_UNUSED_SUPPRESSION and (
                (marker.path, marker.line, marker.column) in unjudged
                or (
                    not self.strict
                    and any(code == CODE_DYNAMIC_VALUE for code, _, _ in marker.targets)
                )
            ):
                continue
            failing.append(state)
        return tuple(failing)

    @property
    def exit_code(self) -> int:
        """1 when any result fails (``fails``) or any marker does (``failing_markers``); else 0."""
        if any(self.fails(result) for result in self.results):
            return 1
        return 1 if self.failing_markers else 0
