"""The ``--json`` documents. This module IS the machine-readable contract.

Kept small and greppable on purpose: if a key is not built here it does not
exist, so "what does tripl emit" is answerable by reading one file. That promise
is why the ``scans``/``drifts`` documents live here too rather than beside their
command modules — and it is also why this module sits at the package root rather
than inside ``diagnostics``: every command emits from it and only ``doctor``
reaches a verdict, so the package name was a claim about eight of the nine
builders below that was simply false. ``test_contract.py`` now pins
the promise instead of leaving it to a docstring: ``"schema_version"`` may be
minted in this module and nowhere else, so "split the builders per command" is
answered mechanically rather than by whoever reads this paragraph next.

STABILITY, within one ``schema_version``:

    Key names are never removed or retyped; ``status`` and ``severity`` values,
    check ``id``s, finding ``code``s, and ``check --list``'s reason codes, value
    kinds and signals are never renamed or repurposed. New
    keys, new check ids and new finding codes may appear in any release without
    a version bump — select by id, never by array index. ``title``, ``summary``
    and ``message`` are prose and may change in any release. ``generated_at``,
    ``duration_ms``, ``requests`` and ``tool_version`` vary per run. Assert on
    ``code`` and ``evidence``. Never assert on prose.

``tripl watch --json`` is JSON LINES rather than one document: one object per
line, flushed as it is produced, because a follow mode that block-buffers into
`jq` shows nothing for minutes and reads as a hang. Every line repeats the whole
envelope. The same stability rule applies to it: within one ``schema_version``
key names are never removed or retyped and event tokens are never renamed or
repurposed; new keys and new tokens may appear in any release. Select by
``event``, never by position. ``message`` is prose — assert on ``event`` and
``data``. ``schema_version`` is SHARED with the doctor and status documents; a
consumer branches on ``command``, never on a per-command version.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tripl_cli import __version__
from tripl_cli.model import (
    Check,
    DriftsSnapshot,
    Finding,
    Instance,
    JsonDict,
    JsonList,
    MutationOutcome,
    PlanRead,
    Report,
    Run,
    ScanJobsSnapshot,
    ScansSnapshot,
    SectionError,
    StatusSnapshot,
    Target,
    Whoami,
    to_rfc3339,
)

if TYPE_CHECKING:
    # Type-only, so the runtime import graph keeps its one direction: ``watch``
    # and ``install`` import this module, never the reverse. The builders still
    # live here because this module is the answer to "what does tripl emit" — a
    # second place to build a document is a second place for it to drift.
    from collections.abc import Sequence
    from pathlib import Path

    from tripl_cli.check.inventory import (
        Forwarder,
        Inventory,
        Location,
        ReadValue,
        UnmatchedGroup,
    )
    from tripl_cli.check.model import CheckReport, Marker, Origin, Suppression
    from tripl_cli.check.values import Value
    from tripl_cli.install.health import HealthOutcome
    from tripl_cli.install.plan import FileWrite, InstallPlan, UpgradePlan
    from tripl_cli.install.shell import Command
    from tripl_cli.plan_branch_pattern import PatternMatch
    from tripl_cli.watch.model import WatchEvent

SCHEMA_VERSION = 1
TOOL_NAME = "tripl"

# The three JSONL line classes. Load-bearing: a consumer counting incidents must
# not count the CLI's own transport trouble, and a consumer measuring how much of
# the window watch was blind for needs `diagnostic` isolated and countable.
WATCH_STREAM_META = "meta"
WATCH_STREAM_EVENT = "event"
WATCH_STREAM_DIAGNOSTIC = "diagnostic"


def _instance_document(instance: Instance) -> JsonDict:
    return {
        "base_url": instance.base_url,
        # Verbatim from Config.sources — "$TRIPL_BASE_URL", "--url", or the path
        # of the config file. "Why is it talking to THAT instance" was a week of
        # the 2026-07-28..31 incident.
        "base_url_source": instance.base_url_source,
        "api_key_source": instance.api_key_source,
        "api_key_scope": instance.api_key_scope,
    }


def _envelope(
    command: str,
    instance: Instance,
    generated_at: str,
    duration_ms: int,
    requests: int,
) -> JsonDict:
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": __version__,
        "command": command,
        "generated_at": generated_at,
        "duration_ms": duration_ms,
        "requests": requests,
        "instance": _instance_document(instance),
    }


def _run_envelope(command: str, run: Run) -> JsonDict:
    return _envelope(
        command, run.instance, to_rfc3339(run.generated_at), run.duration_ms, run.requests
    )


def _error_document(error: SectionError) -> JsonDict:
    return {
        "section": error.section,
        # The CONCRETE path that failed, not its template: an operator following
        # six projects cannot act on a message that does not say which one.
        "endpoint": error.endpoint,
        "status_code": error.status_code,
        "message": error.message,
    }


def _target_document(target: Target | None) -> JsonDict | None:
    if target is None:
        return None
    return {"kind": target.kind, "id": target.id, "name": target.name}


def _finding_document(finding: Finding) -> JsonDict:
    return {
        "code": finding.code,
        "severity": finding.severity.value,
        "project": finding.project,
        "target": _target_document(finding.target),
        "message": finding.message,
        "evidence": dict(finding.evidence),
    }


def plan_branch_document(
    requested: str, status: str | None, *, used_main: bool, pattern: PatternMatch | None
) -> JsonDict:
    """``plan_branch``, as ``check`` and ``codegen`` write it.

    ``pattern`` is a key only when a plan branch pattern made ``requested``.
    """
    document: JsonDict = {
        "requested": requested,
        "status": status,
        "used": "main" if used_main else "branch",
    }
    if pattern is not None:
        document["pattern"] = pattern.document
    return document


def _check_document(check: Check) -> JsonDict:
    return {
        "id": check.id,
        "title": check.title,
        "status": check.status.value,
        "summary": check.summary,
        # Non-null if and only if status == "skip".
        "skip_reason": check.skip_reason,
        "findings": [_finding_document(finding) for finding in check.findings],
    }


def doctor_document(report: Report, *, exit_code: int) -> JsonDict:
    document = _envelope(
        report.command,
        report.instance,
        to_rfc3339(report.generated_at),
        report.duration_ms,
        report.requests,
    )
    document["status"] = report.status.value
    # Echoes the process exit code so a consumer reading only the document knows
    # what the shell saw.
    document["exit_code"] = exit_code
    document["summary"] = report.counts
    document["checks"] = [_check_document(check) for check in report.checks]
    return document


def watch_line(event: WatchEvent, *, seq: int) -> JsonDict:
    """One JSON Lines record. Every key present on every line, without exception.

    ``seq`` is monotonic from 1 within a run and never reused, so a consumer can
    detect truncation and undo a log shipper's reordering. ``time`` is when watch
    OBSERVED the change, not when it happened — every domain timestamp is a
    separately named field inside ``data``.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": __version__,
        "command": "watch",
        "stream": event.stream,
        "seq": seq,
        "time": to_rfc3339(event.time),
        "event": event.event,
        "project": event.project,
        "target": _target_document(event.target),
        "message": event.message,
        "data": dict(event.data),
    }


def status_document(snapshot: StatusSnapshot) -> JsonDict:
    document = _envelope(
        "status",
        snapshot.instance,
        to_rfc3339(snapshot.generated_at),
        snapshot.duration_ms,
        snapshot.requests,
    )
    projects: list[JsonDict] = []
    for project in snapshot.projects:
        coverage: dict[str, Any] | None = None
        if project.coverage is not None:
            coverage = {
                "days": project.coverage.days,
                "pct": project.coverage.pct,
                "matched": project.coverage.matched,
                "total": project.coverage.total,
            }
        projects.append(
            {
                "slug": project.slug,
                "name": project.name,
                "is_demo": project.is_demo,
                "events": {
                    "total": project.event_count,
                    "active": project.active_event_count,
                    "event_types": project.event_type_count,
                },
                "scans": {"total": project.scan_count, "failing": project.failing_scan_count},
                # ProjectResponse.summary.monitoring_signal_count — the backend's
                # own significant open-signal count, so this number equals the
                # app's sidebar badge by construction rather than by a second
                # copy of SIGNIFICANT_MIN_REL_EFFECT (TRAP 2).
                "signals": {"significant_open": project.significant_open_signals},
                "monitors": {"firing": project.firing_monitors},
                "coverage": coverage,
                "errors": [
                    {
                        "section": error.section,
                        "status_code": error.status_code,
                        "message": error.message,
                    }
                    for error in project.errors
                ],
            }
        )
    document["projects"] = projects
    return document


def scans_document(snapshot: ScansSnapshot) -> JsonDict:
    """``tripl scans list``. One document, never JSON Lines — it terminates."""
    document = _run_envelope("scans list", snapshot.run)
    document["projects"] = [
        {
            "slug": project.slug,
            "name": project.name,
            "is_demo": project.is_demo,
            # api.scans.scan_config_summary output: the listed fields plus the
            # derived `dispatchable`. base_query and the tuning knobs are gone.
            "scans": [dict(scan) for scan in project.scans],
            "errors": [_error_document(error) for error in project.errors],
        }
        for project in snapshot.projects
    ]
    return document


def scan_jobs_document(snapshot: ScanJobsSnapshot) -> JsonDict:
    """``tripl scans jobs``. ScanJobResponse rows verbatim, newest first.

    Not trimmed: ``result_summary`` carries the replay chunk progress and
    ``error_message`` is the whole answer to "why did it fail".
    """
    document = _run_envelope("scans jobs", snapshot.run)
    document["project"] = snapshot.project
    document["scan"] = {"id": snapshot.scan_id, "name": snapshot.scan_name}
    document["limit"] = snapshot.limit
    document["jobs"] = [dict(job) for job in snapshot.jobs]
    return document


def drifts_document(snapshot: DriftsSnapshot) -> JsonDict:
    """``tripl drifts list``.

    ``event_types_examined`` versus ``event_types_total`` is per project on
    purpose: the budget is spent round-robin, so one instance-wide ratio would
    name no project — and "we did not look there" is only useful when it says
    where.
    """
    document = _run_envelope("drifts list", snapshot.run)
    document["status_filter"] = snapshot.status_filter
    document["projects"] = [
        {
            "slug": project.slug,
            "name": project.name,
            "is_demo": project.is_demo,
            "event_types_total": project.event_types_total,
            "event_types_examined": project.event_types_examined,
            "truncated": project.truncated,
            "drifts": [
                {
                    # SchemaDriftResponse verbatim — all fourteen fields are
                    # triage material — plus the two facts it cannot carry.
                    **dict(row.drift),
                    "event_type_name": row.event_type_name,
                    "untriaged": row.untriaged,
                }
                for row in project.drifts
            ],
            "errors": [_error_document(error) for error in project.errors],
        }
        for project in snapshot.projects
    ]
    return document


def plan_read_document(read: PlanRead) -> JsonDict:
    """``tripl events <verb>`` and ``tripl plan <verb>`` — ONE shape for all eight.

    The rows land under ``items`` whichever verb produced them, including the
    single-row detail reads, so ``.items[]`` is one selector for the whole family
    rather than eight key names to look up. ``kind`` says what one item is;
    branch on that, never on ``command``'s wording.

    Rows are the API's own objects VERBATIM — no projection. A CLI writes to a
    pipe, where a trimmed row is a field the operator has to go and fetch again;
    the MCP's ``EVENT_LIST_FIELDS`` and friends exist because a model pays for
    every token, which is a different cost and stays with its consumer.
    The one exception in this file remains ``scans list``, whose
    ``base_query`` is kilobytes of free-text SQL.

    ``total``/``offset``/``limit`` are null on the routes that answer a bare
    array, and that null is the statement: nothing was paged, so the rows are
    the whole answer. Where they are non-null, read ``truncated`` rather than
    comparing them yourself.
    """
    document = _run_envelope(read.command, read.run)
    document["project"] = read.project
    # Null means main, on every one of these documents. There is no id for main
    # to carry: `?branch=` is omitted to mean it (see api/branches.py).
    document["branch"] = (
        None if read.branch_id is None else {"id": read.branch_id, "name": read.branch_name}
    )
    document["kind"] = read.kind
    document["total"] = read.total
    document["offset"] = read.offset
    document["limit"] = read.limit
    # Derived here rather than left to the consumer: "the page filled up" and
    # "the resource ended" look identical from `items | length` alone, and the
    # second reading is the one that loses rows silently.
    document["truncated"] = read.truncated
    # Route-level facts, `{}` on the seven verbs whose route reports none. Present
    # on all eight so a consumer never tests for the key.
    document["meta"] = dict(read.meta)
    document["items"] = [dict(item) for item in read.items]
    return document


def _local_envelope(command: str, generated_at: str, duration_ms: int) -> JsonDict:
    """The envelope for the three commands that act on a DIRECTORY, not an instance.

    No ``instance`` block and no ``requests`` count, deliberately: ``install``
    and ``upgrade`` have no configured base URL and no API key — at install time
    the first account does not exist, so no key can — and ``check --list`` scans
    a checkout and talks to no instance at all. Inventing an
    empty instance block would let a consumer believe those fields were merely
    unset. ``schema_version`` is shared with every other document; a consumer
    branches on ``command``.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": __version__,
        "command": command,
        "generated_at": generated_at,
        "duration_ms": duration_ms,
    }


def _file_document(write: FileWrite, root: Path) -> JsonDict:
    try:
        relative = str(write.path.relative_to(root))
    except ValueError:  # pragma: no cover - every planned write is under root
        relative = str(write.path)
    return {
        "path": relative,
        "action": write.action,
        # The mode we ASKED for on the two actions that OPEN THE FILE with one,
        # as a string because 0o600 as an integer is 384 in JSON and nobody
        # reads that as a file mode. NULL on append/kept/unchanged: there the
        # command never set a mode and never read one, and `"mode": "0600"` was
        # a machine-readable claim about the permissions of the secrets file
        # that nothing in this process had checked. The human table
        # has always left that column blank for exactly these actions.
        "mode": f"{write.mode:04o}" if write.sets_mode else None,
        "note": write.note,
        # NAMES only. See install/render.render_generated_names.
        "keys": list(write.keys),
        # Where the replaced file was copied first; null unless one was taken.
        "backup": None if write.backup is None else write.backup.name,
    }


def _command_document(command: Command, returncode: int | None) -> JsonDict:
    """What was run. NOT what it printed.

    ``docker compose pull``/``up -d`` inherit stdout and stderr rather than being
    captured, because a wrapper that swallows compose's progress is worse than
    useless — so their output cannot appear here by construction. The argv, the
    cwd and the exit status can, and do.
    """
    return {
        "argv": list(command.argv),
        "cwd": str(command.cwd) if command.cwd is not None else None,
        "env": dict(command.env),
        "returncode": returncode,
    }


def _commands_document(
    commands: Sequence[Command], results: Sequence[int | None]
) -> list[JsonDict]:
    """Every PLANNED command, with the exit status of the ones that ran.

    A command that was never reached carries ``returncode: null`` rather than
    being omitted: "the pull failed so `up -d` never ran" is exactly the fact a
    consumer needs, and an absent entry would read as "it ran and we lost the
    code".
    """
    codes = [*results, *([None] * max(0, len(commands) - len(results)))]
    return [
        _command_document(command, code) for command, code in zip(commands, codes, strict=False)
    ]


def _health_document(outcome: HealthOutcome | None) -> JsonDict | None:
    if outcome is None:
        return None
    return {
        "status": outcome.status,
        # WHY nothing was polled, null unless status is "skipped". Lets a
        # consumer tell "--wait 0, I opted out" from "there was no origin to
        # poll, so nothing verified this upgrade" - which used to be the same
        # exit 0 with the same sentence.
        "skipped_reason": outcome.skipped_reason or None,
        "waited_seconds": round(outcome.waited_seconds, 1),
        "attempts": outcome.attempts,
        # The last probe's own message, null when it succeeded or was skipped.
        # "HTTP 502" and "ConnectError" send an operator to different logs.
        "last_error": None if outcome.last is None else outcome.last.error,
    }


def install_document(
    plan: InstallPlan,
    *,
    generated_at: str,
    duration_ms: int,
    results: Sequence[int | None],
    health: HealthOutcome | None,
    bootstrap: JsonDict | None,
    exit_code: int,
) -> JsonDict:
    """``tripl install``. One document, on stdout, every human line on stderr."""
    document = _local_envelope("install", generated_at, duration_ms)
    document["directory"] = str(plan.directory)
    # EFFECTIVE, not requested: an existing .env is never overwritten, so on a
    # re-run these are that file's values. `settings` below carries both, and is
    # the field to read when what you want to know is whether a flag took.
    document["app_base_url"] = plan.app_base_url
    document["image"] = plan.image
    document["version"] = plan.version
    document["settings"] = [
        {
            "name": setting.name,
            "requested": setting.requested,
            "effective": setting.effective,
            "kept": setting.kept,
            "applied": setting.applied,
        }
        for setting in plan.settings
    ]
    document["dry_run"] = plan.dry_run
    document["files"] = [_file_document(write, plan.directory) for write in plan.writes]
    # NAMES of the secrets generated this run. There is a test asserting no
    # generated VALUE appears anywhere in this document.
    document["secrets_generated"] = list(plan.secrets_generated)
    document["commands"] = _commands_document(plan.commands, results)
    document["health"] = _health_document(health)
    document["bootstrap"] = bootstrap
    document["exit_code"] = exit_code
    return document


def upgrade_document(
    plan: UpgradePlan,
    *,
    generated_at: str,
    duration_ms: int,
    results: Sequence[int | None],
    health: HealthOutcome | None,
    exit_code: int,
) -> JsonDict:
    """``tripl upgrade``. ``ordering`` is how the two tags compared, or ``unknown``."""
    document = _local_envelope("upgrade", generated_at, duration_ms)
    document["directory"] = str(plan.directory)
    document["current_version"] = plan.current
    document["target_version"] = plan.target
    document["ordering"] = plan.ordering
    document["dry_run"] = plan.dry_run
    document["backup_command"] = plan.backup_command
    # Non-null once .env has been rewritten, which is the fact a rollback needs.
    document["env_backup"] = None if plan.env_backup is None else plan.env_backup.name
    document["commands"] = _commands_document(plan.commands, results)
    document["health"] = _health_document(health)
    document["exit_code"] = exit_code
    return document


def mutation_document(outcome: MutationOutcome) -> JsonDict:
    """``tripl scans run|cancel``, ``tripl drifts dismiss|reopen`` and ``tripl annotate``.

    ``request`` is what WOULD be or WAS sent, method/path/params/body only. Every
    per-command key is present on every mutation, null where it does not apply.
    """
    document = _run_envelope(outcome.command, outcome.run)
    document["dry_run"] = outcome.dry_run
    document["request"] = dict(outcome.request)
    document["project"] = outcome.project
    document["scan"] = (
        None if outcome.scan_id is None else {"id": outcome.scan_id, "name": outcome.scan_name}
    )
    document["job_id"] = outcome.job_id
    document["drift_id"] = outcome.drift_id
    document["action"] = outcome.action
    document["deduplicated"] = outcome.deduplicated
    # Null under --dry-run, always: nothing was sent, so there is no result and
    # a consumer must not be able to read one.
    document["result"] = None if outcome.result is None else dict(outcome.result)
    return document


def check_document(report: CheckReport) -> JsonDict:
    """``tripl check --json``: one row per call site (static) or captured event (payloads).

    Every result is listed, the passing ones included, so a consumer can count
    coverage as well as failures. ``status`` is ``ok``, ``warning``, ``error`` or
    ``dynamic`` (nothing about the call was knowable statically, so nothing was
    sent for it). ``location.column`` is null for a payload; ``location.line``
    is the NDJSON line, or 1 for an event in a JSON array (``snippet`` then
    names its position). Finding ``code``s are the validator's plus the CLI's
    own ``dynamic_value`` (``--strict`` only), ``oversize_value`` (a value over
    the validator's size limits, sent as null), ``no_verdict``, and the lint's
    ``name_characters``, ``name_pattern`` and ``duplicate_constant`` (only
    with a ``lint:`` section in the check config). A finding's
    ``fingerprint`` is the line-free identity every machine format shares (see
    ``check/fingerprint.py``). ``skipped`` lists the configured files the scan
    did not read.

    When the scan read a ``tripl-check-ignore`` marker, and only then, the
    document says what the markers did: ``suppressions`` lists every one,
    ``summary`` gains ``suppressed`` (findings) and ``failing`` (results), each
    result ``fails``, and each finding ``suppression`` and ``fails``. ``status``
    stays the plan's verdict; ``fails`` says whether it fails the run. With no
    marker the document is exactly what it was before markers existed.

    With ``--strict-suppressions``, and only then, ``summary`` gains
    ``failing_suppressions`` (the markers that fail the run) and each entry of
    ``suppressions`` ``fails``. ``summary.failing`` still counts results alone,
    so ``exit_code`` can be 1 with ``failing`` 0: a marker failed the run.

    Under a gate (``--new-from-rev``, ``--new-from-patch``), and only then, the
    top-level ``gate`` says what was compared (``check/gate.py``), ``summary``
    gains ``failing``, each result ``fails`` and ``in_change`` (the change
    made the item new or changed), and each finding ``in_change``, ``cause``
    (``plan_branch`` for one the plan branch brought in) and ``fails``.
    ``exit_code`` is the gated one.

    Under a baseline (``--baseline``, ``--write-baseline``), and only then,
    the top-level ``baseline`` says what the file held and this run matched
    (``check/baseline.py``), ``summary`` gains ``failing``, each result
    ``fails``, and each finding ``baselined`` and ``fails``.

    Pinned to a plan revision (``--revision``, or ``revision:`` in the check
    config), and only then, the top-level ``plan`` names the revision that
    judged the calls: ``revision``, ``plan_hash``, ``created_at``.

    With ``--coverage``, and only then, the top-level ``coverage`` lists the
    planned events no call of this run sends (``check/coverage.py``).

    With ``--upload``, and only then, the top-level ``upload`` says whether
    tripl recorded the run and as what (``check/upload.py``). A failed upload
    is ``ok: false`` with its ``error``; it never changes ``exit_code``.

    ``plan_branch`` says which working plan branch the run asked for and what
    it read: ``requested`` (its name), ``status`` (its review status, null when
    no branch has the name) and ``used`` (``branch``, or ``main`` when
    ``--branch-if-exists`` read main instead). Null when no branch was asked
    for, or the one asked for is main itself. ``branch`` stays what was read.
    With a plan branch pattern, and only then, it also holds ``pattern``:
    ``pattern`` (the regex), ``name`` (what it was applied to) and ``match``
    (what it found, null for nothing, when ``requested`` is ``name`` and
    ``used`` is ``main``).

    With ``used`` ``branch``, and only then, it also holds ``merged_with_main``
    (``check/merged.py``): whether the calls were judged against the branch
    merged into current main (``used``), and if not, why (``unavailable``: the
    instance's reason, ``server_too_old`` for an instance older than the merge,
    ``branch_ended`` for a merged or closed branch) with the instance's
    ``message``; ``behind_main`` (main changed since the branch opened, null
    when unknown); ``main_changed`` (main changed during the run); and
    ``conflicts``, the fields both sides changed (``entity_type``, ``name``,
    ``label``, ``parent``, ``field``, ``kind``, ``taken``, ``stored_choice``,
    ``affects_check``). Null when no call was sent.
    """
    from tripl_cli.check.baseline import baseline_document
    from tripl_cli.check.coverage import coverage_document
    from tripl_cli.check.fingerprint import finding_fingerprints
    from tripl_cli.check.gate import gate_document
    from tripl_cli.check.merged import document as merged_document
    from tripl_cli.check.model import finding_fails
    from tripl_cli.check.upload import upload_document
    from tripl_cli.check.validate import summary

    document = _run_envelope("check", report.run)
    document["project"] = report.project
    document["branch"] = (
        None if report.branch_id is None else {"id": report.branch_id, "name": report.branch_name}
    )
    document["plan_branch"] = (
        None
        if report.branch_requested is None
        else plan_branch_document(
            report.branch_requested,
            report.branch_status,
            used_main=report.branch_id is None,
            pattern=report.branch_pattern,
        )
    )
    if report.branch_requested is not None and report.branch_id is not None:
        document["plan_branch"]["merged_with_main"] = (
            None if report.merged_with_main is None else merged_document(report.merged_with_main)
        )
    document["mode"] = report.mode
    document["strict"] = report.strict
    document["config"] = report.config_path
    document["files_scanned"] = report.files_scanned
    document["skipped"] = [{"path": skip.path, "reason": skip.reason} for skip in report.skipped]
    marked = bool(report.markers)
    gated = report.gate is not None
    based = report.baseline is not None
    weighed = marked or gated or based
    counts = summary(report.results)
    if marked:
        counts["suppressed"] = report.suppressed
    if weighed:
        counts["failing"] = sum(1 for result in report.results if report.fails(result))
    failing_markers = set(report.failing_markers)
    if report.strict_suppressions:
        counts["failing_suppressions"] = len(failing_markers)
    document["summary"] = counts
    document["exit_code"] = report.exit_code
    if gated:
        document["gate"] = gate_document(report)
    if based:
        document["baseline"] = baseline_document(report)
    if report.plan is not None:
        document["plan"] = {
            "revision": report.plan.revision,
            "plan_hash": report.plan.plan_hash,
            "created_at": report.plan.created_at,
        }
    if report.coverage is not None:
        document["coverage"] = coverage_document(report.coverage)
    if report.upload is not None:
        document["upload"] = upload_document(report.upload)
    document["results"] = [
        {
            "status": result.status,
            "location": _origin_document(result.item.origin),
            "snippet": result.item.origin.snippet,
            "event_type": result.item.event_type,
            "name": result.item.name,
            "fields": dict(result.item.fields),
            "properties": (
                None if result.item.properties is None else dict(result.item.properties)
            ),
            "complete": result.item.complete,
            "dynamic": list(result.item.dynamic),
            "event_id": result.event_id,
            "identity": result.identity,
            "findings": [
                {
                    "code": finding.code,
                    "severity": finding.severity,
                    "field": finding.field,
                    "rule": finding.rule,
                    "message": finding.message,
                    "fingerprint": fingerprint,
                    **(
                        {"suppression": _suppression_document(finding.suppression)}
                        if marked
                        else {}
                    ),
                    **({"in_change": finding.in_change, "cause": finding.cause} if gated else {}),
                    **({"baselined": finding.baselined} if based else {}),
                    **({"fails": finding_fails(finding, report.strict)} if weighed else {}),
                }
                for finding, fingerprint in zip(result.findings, fingerprints, strict=True)
            ],
            **({"fails": report.fails(result)} if weighed else {}),
            **({"in_change": result.in_change} if gated else {}),
        }
        for result, fingerprints in zip(report.results, finding_fingerprints(report), strict=True)
    ]
    if marked:
        document["suppressions"] = [
            {
                "location": {
                    "path": state.marker.path,
                    "line": state.marker.line,
                    "column": state.marker.column,
                },
                "targets": [
                    {"code": code, "field": field, "rule": rule}
                    for code, field, rule in state.marker.targets
                ],
                "reason": state.marker.reason,
                "used": state.used,
                "problem": state.marker.problem,
                **({"fails": state in failing_markers} if report.strict_suppressions else {}),
            }
            for state in report.markers
        ]
    return document


def _suppression_document(suppression: Suppression | None) -> JsonDict | None:
    if suppression is None:
        return None
    return {
        "reason": suppression.reason,
        "location": {
            "path": suppression.path,
            "line": suppression.line,
            "column": suppression.column,
        },
    }


def _origin_document(origin: Origin) -> JsonDict:
    return {
        "path": origin.path,
        "line": origin.line,
        "column": origin.column,
        "end_line": origin.end_line,
        "end_column": origin.end_column,
    }


def check_list_document(
    found: Inventory,
    *,
    generated_at: str,
    duration_ms: int,
    project: str | None,
    config: str | None,
) -> JsonDict:
    """``tripl check --list --json``: what the scan read from every matched call, and why not.

    Check's scan-only mode, so it has its own ``command`` and the local
    envelope: it talks to no instance. ``config`` is null in discovery mode (no
    check config: the repository was scanned for calls that look like
    tracking, and ``truncated`` says the walk stopped at its file cap). Every
    key is always present with a fixed type. ``reason`` codes
    (``check.model.REASON_CODES``), value ``kind``s and ``signal``s are the
    stable vocabulary; ``items`` are the ones ``tripl check`` would build,
    within the validator's size limits, ``sent`` false for a call it reports
    as dynamic and sends nothing for. ``lint`` says whether the check config
    has a ``lint:`` section; each call's ``lint`` lists the lint's findings on
    it, and ``summary.lint`` counts the calls with one, per code.
    ``suppressions`` are the ``tripl-check-ignore`` markers read: under a call
    the valid ones covering it, at the top level every one with the number of
    matched ``calls`` it covers (the check document has ``used`` there, which
    takes verdicts).
    """
    from tripl_cli.check.inventory import summarize
    from tripl_cli.check.payloads import enforce_limits

    summary = summarize(found)
    document = _local_envelope("check --list", generated_at, duration_ms)
    document["project"] = project
    document["config"] = config
    document["root"] = str(found.root)
    document["truncated"] = found.truncated
    document["files_scanned"] = found.files
    document["skipped"] = [{"path": skip.path, "reason": skip.reason} for skip in found.skipped]
    document["lint"] = found.linted
    document["summary"] = {
        "calls": summary.calls,
        "items": summary.items,
        "fully_read": summary.fully_read,
        "not_sent": summary.not_sent,
        "dynamic": dict(summary.dynamic),
        # The same (call, target) pairs as `dynamic`, by reason.
        "reasons": {target: dict(codes) for target, codes in summary.reasons.items()},
        "targets": {name: dict(counts) for name, counts in summary.targets.items()},
        # Each field once, however many labels reached it (`field_map` can merge two).
        "default_label_fields": {
            name: list(dict.fromkeys(field for field, _ in pairs))
            for name, pairs in summary.default_label_fields.items()
        },
        "lint": dict(summary.lint),
        "suppressions": {
            "markers": summary.markers,
            "invalid": summary.markers_invalid,
            "no_call": summary.markers_no_call,
            "calls_covered": summary.calls_covered,
        },
    }
    document["calls"] = [
        {
            "location": _origin_document(call.origin),
            "snippet": call.origin.snippet,
            "event_type": call.event_type,
            "read": {
                "name": _read_document(call.read.name),
                "fields": {name: _read_document(value) for name, value in call.read.fields.items()},
                "properties": _read_document(call.read.properties),
                "unmapped": list(call.read.unmapped),
                # An object argument the scan could not read, which is why
                # none of its keys reached a target; null otherwise.
                "object_argument": _read_document(call.read.unread_object),
                # Target -> `set` or `compose`: a value the call spec gives
                # itself, or builds from several arguments; `{}` when every
                # value came from one argument.
                "from_spec": dict(call.read.from_spec),
            },
            "dynamic": dict(call.dynamic),
            "items": [
                {
                    "name": item.name,
                    "fields": dict(item.fields),
                    "properties": None if item.properties is None else dict(item.properties),
                    "sent": item.sendable,
                }
                for item in map(enforce_limits, call.items)
            ],
            "lint": [
                {
                    "code": finding.code,
                    "severity": finding.severity,
                    "field": finding.field,
                    "message": finding.message,
                }
                for finding in call.lint
            ],
            "suppressions": [
                {
                    "location": _marker_location(suppression),
                    "targets": _marker_targets(suppression),
                    "reason": suppression.reason,
                }
                for suppression in call.suppressions
            ],
        }
        for call in found.calls
    ]
    document["suppressions"] = [
        {
            "location": _marker_location(entry.marker),
            "text": entry.marker.text,
            "targets": _marker_targets(entry.marker),
            "reason": entry.marker.reason,
            "problem": entry.marker.problem,
            "calls": entry.calls,
        }
        for entry in found.markers
    ]
    document["forwarders"] = [_forwarder_document(forwarder) for forwarder in found.forwarders]
    document["unmatched"] = [_unmatched_document(group) for group in found.unmatched]
    return document


def _marker_location(marker: Marker | Suppression) -> JsonDict:
    return {"path": marker.path, "line": marker.line, "column": marker.column}


def _marker_targets(marker: Marker | Suppression) -> list[JsonDict]:
    return [{"code": code, "field": field, "rule": rule} for code, field, rule in marker.targets]


def _read_document(read: ReadValue | None) -> JsonDict | None:
    """A matched call's top-level value, with its reason as refined from its function."""
    if read is None:
        return None
    declared = read.declared
    where = (
        None
        if declared is None
        else {
            "function": declared.function,
            "line": declared.line,
            # The type a Swift `init` or a TypeScript `constructor` builds, which
            # is what its callers write; null for any other function.
            "type": declared.type,
        }
    )
    return _value_document(read.value, reason=read.reason, declared=where)


def _value_document(
    value: Value, *, reason: str | None = None, declared: JsonDict | None = None
) -> JsonDict:
    """One value, every key present. An entry keeps the evaluator's own reason, never a function."""
    dynamic = value.kind == "dynamic"
    return {
        # `template` is text with `${…}` holes for the interpolated parts.
        "kind": "template" if value.kind == "text" and value.interpolated else value.kind,
        "text": value.text if value.kind == "text" else None,
        "choices": list(value.choices) if value.kind == "choices" else [],
        "entries": (
            {key: _value_document(entry) for key, entry in value.entries}
            if value.kind == "entries"
            else None
        ),
        "reason": (reason or value.reason or None) if dynamic else None,
        "expression": (value.expression or None) if dynamic else None,
        "declared": declared,
    }


def _forwarder_document(forwarder: Forwarder) -> JsonDict:
    callers = forwarder.callers
    first = callers.first_unmatched
    return {
        "function": forwarder.function,
        "location": {"path": forwarder.location.path, "line": forwarder.location.line},
        "parameters": [
            {
                "name": parameter.name,
                "index": parameter.index,
                "label": parameter.label,
                "targets": list(parameter.targets),
                # Passed on whole as a tracking call's object argument.
                "object_argument": parameter.object_argument,
            }
            for parameter in forwarder.parameters
        ],
        "calls": forwarder.calls,
        # By name alone, the forwarder's own body left out: in its file and
        # elsewhere, a call of another function of the same name counts too.
        # The `*_same_language` keys count the calls elsewhere only in files of
        # the forwarder's own language.
        "callers": {
            "same_file": callers.same_file,
            "same_file_matched": callers.same_file_matched,
            "other_files": callers.other_files,
            "other_files_matched": callers.other_files_matched,
            "first_unmatched": _location_document(first),
            "other_files_same_language": callers.other_files_same_language,
            "other_files_same_language_matched": callers.other_files_same_language_matched,
            "first_unmatched_same_language": _location_document(
                callers.first_unmatched_same_language
            ),
        },
        "language": forwarder.language,
    }


def _location_document(place: Location | None) -> JsonDict | None:
    if place is None:
        return None
    return {"path": place.path, "line": place.line, "column": place.column}


def _unmatched_document(group: UnmatchedGroup) -> JsonDict:
    return {
        "method": group.method,
        "receivers": dict(group.receivers),
        "signal": group.signal,
        "calls": group.calls,
        "first": {"path": group.first.path, "line": group.first.line, "column": group.first.column},
        "example": group.example,
    }


def codegen_document(
    run: Run,
    *,
    project: str,
    branch: JsonDict | None,
    revision: str | None,
    check: bool,
    files: Sequence[JsonDict],
    exit_code: int,
    plan_branch: JsonDict | None = None,
) -> JsonDict:
    """``tripl codegen --json``: one row per file, with what happened to it.

    ``plan_branch`` is the same object as in ``tripl check --json``: the plan
    branch asked for, its status, and whether it or main was read; with
    ``merged_with_main`` when the plan branch was read.

    ``status`` is ``created``, ``changed``, ``unchanged`` or ``stale`` (a file
    this run no longer produces, carrying the generated-file marker). Under
    ``--check`` nothing is written and any status but ``unchanged`` is drift
    (``exit_code`` 1); otherwise the created/changed files were written and the
    stale ones removed. ``event_type`` is null for the shared transport file.
    """
    document = _run_envelope("codegen", run)
    document["project"] = project
    document["branch"] = branch
    document["plan_branch"] = plan_branch
    document["revision"] = revision
    document["check"] = check
    document["files"] = [dict(item) for item in files]
    document["exit_code"] = exit_code
    return document


def export_document(
    run: Run,
    *,
    project: str,
    branch: JsonDict | None,
    export_format: str,
    revision: str | None,
    files: Sequence[str],
    schemas: int,
    merged_with_main: JsonDict | None = None,
) -> JsonDict:
    """``tripl export --json``: what was exported and where it was written.

    ``files`` lists the paths written (empty when the export went to stdout, in
    which case the export itself is NOT embedded — use ``--out -`` for that).
    ``schemas`` counts the event schemas in a ``jsonschema`` export, else 0.
    ``merged_with_main`` is what the instance did with a plan branch merged
    with main (``codegen/merged.py``), the object ``tripl check --json`` has
    under ``plan_branch``; ``None`` when no plan branch was read.
    """
    document = _run_envelope("export", run)
    document["project"] = project
    document["branch"] = branch
    document["format"] = export_format
    document["revision"] = revision
    document["files"] = list(files)
    document["schemas"] = schemas
    document["merged_with_main"] = merged_with_main
    return document


def whoami_document(whoami: Whoami) -> JsonDict:
    """``tripl whoami --json``: the account, the key's reach and access, its organization.

    ``reach`` is ``instance`` or ``project``; for a project-bound key every
    account key is ``null`` (``/auth/me`` is out of such a key's reach).
    """
    document = _run_envelope("whoami", whoami.run)
    document["reach"] = whoami.reach
    document["access"] = whoami.access
    document["user"] = (
        None
        if whoami.user_id is None
        else {"id": whoami.user_id, "email": whoami.email, "name": whoami.name}
    )
    document["org"] = whoami.org
    document["role"] = whoami.role
    document["is_platform_admin"] = whoami.is_platform_admin
    document["orgs"] = list(whoami.orgs)
    return document


def verdicts_summary_document(run: Run, project: str, summary: JsonDict) -> JsonDict:
    """``tripl verdicts summary --json``: the route's summary, under the common envelope.

    ``precision`` is a 0..1 ratio, ``null`` when no ``real_issue`` or
    ``false_positive`` verdict was given. ``scopes`` is worst first and may be a
    prefix of ``scopes_total``.
    """
    document = _run_envelope("verdicts summary", run)
    document["project"] = project
    for key in (
        "since",
        "until",
        "days",
        "total",
        "counts",
        "precision",
        "scopes",
        "scopes_total",
    ):
        document[key] = summary.get(key)
    return document


def verdicts_export_document(
    run: Run, project: str, items: JsonList, total: int, truncated: bool
) -> JsonDict:
    """``tripl verdicts export --format json``: every labelled signal fetched.

    ``total`` is the route's count of the whole filtered set; ``truncated`` is
    true when ``--max-rows`` stopped the walk before it, so ``len(items) < total``.
    """
    document = _run_envelope("verdicts export", run)
    document["project"] = project
    document["total"] = total
    document["truncated"] = truncated
    document["items"] = items
    return document
