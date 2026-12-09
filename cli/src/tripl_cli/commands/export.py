"""``tripl export`` — the plan as a JSON Schema bundle, or as the ``tripl codegen`` model.

One word: it reads a project's plan as a whole. ``--format jsonschema`` (the
default) asks ``GET …/plan/export`` for one JSON Schema (draft 2020-12) per
event — required fields, enums from allowed values, patterns and bounds from
field contracts — and writes, under ``--out DIR``::

    DIR/bundle.json                          the whole bundle, as served
                                             (less ``merged_with_main``)
    DIR/<event type>/<identity>.schema.json  one schema per event

``--format codegen_model`` writes ``DIR/codegen_model.json``, the input of
``tripl codegen --model`` (offline generation, custom template development).
Without ``--out`` the export is printed to stdout instead.

An open plan branch is exported merged with current main, as ``tripl codegen``
and ``tripl check`` read it (``codegen/merged.py``). What the instance did (the
export's ``merged_with_main``) goes to stderr and ``--json``, never into the
export written: it names main's hash, which moves whenever main does, so a
committed export would change with no change to the plan it holds.

File names come from plan strings, so they are sanitised to
``[A-Za-z0-9._-]`` and can never climb out of ``DIR``; two identities that
sanitise alike get ``-2``, ``-3``. JSON is written with sorted keys and a
trailing newline, so a committed export diffs cleanly between revisions; a
schema the ``bundle.json`` already in ``DIR`` placed there and this export
does not write (an event that left the plan) is removed when that bundle is of
the same plan branch, and nothing else.

Exit codes: 0 written; 1 the instance refused the request, or a file could not
be written; 2 a bad invocation; 4 the instance was unavailable, so nothing was
written.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from tripl_cli.api import plan_export
from tripl_cli.codegen import merged as codegen_merged
from tripl_cli.commands import add_json, add_timeout
from tripl_cli.commands._check_config import (
    add_check_config,
    add_project_flag,
    check_config_of,
    project_of,
)
from tripl_cli.commands._plan import add_branch, branch_request
from tripl_cli.commands.codegen import (
    branch_document,
    display_path,
    fetch_export,
    merge_lines,
    merged_with,
)
from tripl_cli.config import Config
from tripl_cli.errors import EXIT_OK, TriplConfigError, TriplError
from tripl_cli.model import JsonDict, as_dict
from tripl_cli.render import render_header
from tripl_cli.report import export_document

BUNDLE_FILE = "bundle.json"
MODEL_FILE = "codegen_model.json"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def register(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    parser = subparsers.add_parser(
        "export",
        parents=[parent],
        help="export the plan as JSON Schema (one schema per event), or as the codegen model",
        description=(
            "Export the tracking plan: --format jsonschema writes one JSON Schema per event "
            "plus the whole bundle; --format codegen_model writes the model `tripl codegen "
            "--model` reads. Without --out, the export is printed to stdout."
        ),
    )
    parser.add_argument(
        "--format",
        dest="export_format",
        choices=plan_export.FORMATS,
        required=True,
        # Required rather than defaulted, so a future format is never picked by default.
        help="what to export: jsonschema (one schema per event) or codegen_model",
    )
    parser.add_argument(
        "--out",
        dest="out",
        metavar="DIR",
        type=Path,
        help="write into DIR (created if missing) instead of printing to stdout",
    )
    add_check_config(parser)
    add_project_flag(parser)
    add_branch(parser)
    add_json(parser)
    add_timeout(parser)
    parser.set_defaults(handler=run)


def safe_name(text: str) -> str:
    """A plan string as one path segment: never empty, ``.``/``..`` or a separator."""
    name = _UNSAFE.sub("_", text).strip("._") or "_"
    return name[:120]


def dumps(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def schema_files(bundle: JsonDict, out: Path, *, first_slash: bool = False) -> dict[Path, Any]:
    """``{path: schema}`` for every schema in a ``jsonschema`` bundle.

    ``first_slash``: where an export before ``_key_parts`` read the schema's
    own event type placed it, the type ending at the key's first ``/``.
    """
    files: dict[Path, Any] = {}
    taken: set[Path] = set()
    for key in sorted(as_dict(bundle.get("schemas"))):
        schema = as_dict(bundle.get("schemas"))[key]
        event_type, identity = _key_parts(str(key), None if first_slash else schema)
        directory = out / safe_name(event_type)
        stem = safe_name(identity or event_type)
        path = directory / f"{stem}.schema.json"
        number = 2
        while path in taken:
            path = directory / f"{stem}-{number}.schema.json"
            number += 1
        taken.add(path)
        files[path] = schema
    return files


def _key_parts(key: str, schema: Any) -> tuple[str, str]:
    """``(event type, identity)`` of a ``<event type>/<identity>`` key.

    An event type's name may hold a ``/`` itself (``web/app``): the schema's
    own ``x-tripl.event_type`` says where the type ends. Without it, the
    first ``/`` does.
    """
    annotation = as_dict(as_dict(schema).get("x-tripl"))
    named = annotation.get("event_type")
    if isinstance(named, str) and named and key.startswith(f"{named}/"):
        return named, key[len(named) + 1 :]
    event_type, _, identity = key.partition("/")
    return event_type, identity


def without_merge_report(payload: JsonDict) -> JsonDict:
    """The export as written: everything served but ``merged_with_main``.

    That report carries main's hash, conflicts and ``behind_main``, which move
    with main even when nothing the export holds does; leaving it out keeps the
    same plan (the same ``plan_hash``) written byte-identical.
    """
    return {key: value for key, value in payload.items() if key != "merged_with_main"}


def _write(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    except OSError as exc:
        raise TriplError(f"cannot write {path}: {exc}") from None


def _previous_schemas(out: Path, bundle: JsonDict) -> list[Path]:
    """The schema files the export already in ``out`` wrote, by its ``bundle.json``.

    Only these are ever removed, and only when that export is of the plan
    branch ``bundle`` is of (its ``branch_id``): an export of another project
    or branch into the same ``DIR`` removes nothing it placed. A file in
    ``DIR`` no export wrote stays.
    """
    try:
        previous = json.loads((out / BUNDLE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(previous, dict) or any(
        previous.get(key) != bundle.get(key) for key in ("branch_id", "branch")
    ):
        return []
    # An older CLI put an event type named with a `/` elsewhere: its files count too.
    return list({**schema_files(previous, out), **schema_files(previous, out, first_slash=True)})


def _remove(paths: list[Path], out: Path) -> list[Path]:
    """Delete ``paths``, and each event-type directory that leaves empty."""
    removed: list[Path] = []
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise TriplError(f"cannot remove {path}: {exc}") from None
        removed.append(path)
        if path.parent != out:
            # Not removed while it holds other schemas, or files of the user's own.
            with contextlib.suppress(OSError):
                path.parent.rmdir()
    return removed


def run(args: argparse.Namespace, config: Config) -> int:
    out: Path | None = args.out
    if args.as_json and out is None:
        raise TriplConfigError(
            "--json puts its report on stdout, where the export would go too; add --out DIR."
        )
    check_config = check_config_of(args)
    project = project_of(args, check_config, "export")
    # The check config's branch keys mean here what they mean to `tripl check`.
    # The environment variable is not read: this command has no --branch-if-exists.
    asked = branch_request(
        args,
        config_branch=None if check_config is None else check_config.branch,
        config_branch_if_exists=None if check_config is None else check_config.branch_if_exists,
        config_pattern=None if check_config is None else check_config.plan_branch_pattern,
        environment=False,
    )
    fmt: str = args.export_format
    payload, branch, run_facts = fetch_export(config, project, asked, fmt, timeout=args.timeout)
    note = branch.describe(fallback_flag=False)
    if note is not None:
        # On stderr always: stdout may be carrying the export itself.
        print(note, file=sys.stderr)
    merged = merged_with(branch, payload)
    for line in merge_lines(branch, merged, verb="exported"):
        print(line, file=sys.stderr)
    payload = without_merge_report(payload)
    revision = payload.get("revision")
    revision_text = None if revision is None or isinstance(revision, dict) else str(revision)
    schemas = len(as_dict(payload.get("schemas"))) if fmt == plan_export.FORMAT_JSONSCHEMA else 0

    if out is None:
        sys.stdout.write(dumps(payload))
        return EXIT_OK
    written: list[Path] = []
    removed: list[Path] = []
    if fmt == plan_export.FORMAT_JSONSCHEMA:
        files = schema_files(payload, out)
        stale = [path for path in _previous_schemas(out, payload) if path not in files]
        _write(out / BUNDLE_FILE, dumps(payload))
        written.append(out / BUNDLE_FILE)
        for path, schema in files.items():
            _write(path, dumps(schema))
            written.append(path)
        removed = _remove(stale, out)
    else:
        _write(out / MODEL_FILE, dumps(payload))
        written.append(out / MODEL_FILE)

    human = sys.stderr if args.as_json else sys.stdout
    instance = run_facts.instance
    print(render_header("export", instance.base_url, instance.base_url_source), file=human)
    print(file=human)
    jsonschema = fmt == plan_export.FORMAT_JSONSCHEMA
    what = f"{schemas} event schemas" if jsonschema else "the codegen model"
    print(
        f"Exported {what} of {project} ({branch.name or 'main'}, revision "
        f"{revision_text or 'unknown'}) to {out}: {len(written)} files.",
        file=human,
    )
    if removed:
        print(
            f"Removed {len(removed)} schema file(s) of events no longer in the export.",
            file=human,
        )
    if args.as_json:
        document = export_document(
            run_facts,
            project=project,
            branch=branch_document(branch),
            export_format=fmt,
            revision=revision_text,
            files=[display_path(path) for path in written],
            schemas=schemas,
            merged_with_main=codegen_merged.document(merged),
        )
        json.dump(document, sys.stdout)
        sys.stdout.write("\n")
    return EXIT_OK
