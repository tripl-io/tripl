"""``tripl verdicts`` — how well the detector's signals held up, from the verdicts people gave.

Two READS of one project, both over the verdicts stored on signals (the four
kinds the Anomalies page writes):

* ``summary`` prints the verdict counts, the detector's precision
  (``real_issue / (real_issue + false_positive)``) and the same per scope, worst
  first.
* ``export`` writes one row per labelled signal, for calibrating the detector on
  labelled data. It follows the route's ``next_cursor`` to the end, so the file
  is the whole set, not the first page. A walk cut short by ``--max-rows`` is
  REPORTED and exits 1: a labelled set that is quietly shorter than it looks
  would skew exactly the calibration it is for.

Every route here is per project, so both verbs take exactly one ``--project``.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import UTC, datetime

import httpx

from tripl_cli.api import monitoring as monitoring_api
from tripl_cli.commands import (
    add_json,
    add_project,
    add_timeout,
    bounded_datetime,
    bounded_int,
    group_help,
    require_single_project,
)
from tripl_cli.config import Config, require_base_url
from tripl_cli.diagnostics.collect import Reader, instance_of
from tripl_cli.errors import EXIT_FAILURE, EXIT_OK, TriplConfigError
from tripl_cli.model import (
    JsonDict,
    JsonList,
    Run,
    as_dict,
    page_items,
    page_total,
    text_of,
    to_rfc3339,
)
from tripl_cli.render import render_header, render_verdict_summary
from tripl_cli.report import verdicts_export_document, verdicts_summary_document
from tripl_cli.runner import run_async

FORMAT_CSV = "csv"
FORMAT_JSON = "json"
FORMATS: tuple[str, ...] = (FORMAT_CSV, FORMAT_JSON)

# The default ceiling on an export, and the reason the flag exists: a walk is
# one request per 200 rows, so an unbounded one against a very large project is
# a job nobody asked for. A project with more labelled signals than this is told
# so rather than handed a prefix.
DEFAULT_MAX_ROWS = 10_000
MAX_ROWS_CEILING = 1_000_000


def register(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    parser = subparsers.add_parser(
        "verdicts",
        parents=[parent],
        help="summarise and export the verdicts given on a project's signals",
        description=(
            "Read-only. The verdicts people gave on signals (expected, tracking_bug, "
            "false_positive, real_issue): a precision summary per project and scope, and an "
            "export of the labelled signals. Needs a tk_r_ key. A verdict that exists only on "
            "an incident, with no row on the signal, is not counted."
        ),
    )
    verbs = parser.add_subparsers(dest="verdicts_command", metavar="<verb>")
    _register_summary(verbs, parent)
    _register_export(verbs, parent)
    parser.set_defaults(handler=group_help(parser))


def _register_summary(
    verbs: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    parser = verbs.add_parser(
        "summary",
        parents=[parent],
        help="verdict counts and detector precision, per scope",
        description=(
            "Counts the verdicts on signals whose bucket falls in the last --days days, "
            "prints the precision (real_issue / (real_issue + false_positive); n/a when "
            "neither was given) and a table per scope, worst first."
        ),
    )
    add_project(parser, single=True)
    parser.add_argument(
        "--days",
        dest="days",
        metavar="N",
        type=bounded_int("--days", 1, monitoring_api.VERDICT_DAYS_MAX),
        default=monitoring_api.VERDICT_DAYS_DEFAULT,
        help=(
            f"how many days back, by the signal's bucket (1 to {monitoring_api.VERDICT_DAYS_MAX}, "
            f"default: {monitoring_api.VERDICT_DAYS_DEFAULT})"
        ),
    )
    add_json(parser)
    add_timeout(parser)
    parser.set_defaults(handler=run_summary)


def _register_export(
    verbs: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    parser = verbs.add_parser(
        "export",
        parents=[parent],
        help="export the labelled signals, one row per verdict",
        description=(
            "One row per verdict, oldest signal first: scope, bucket, direction, actual and "
            "expected value (empty when the detector's row for that bucket is gone), verdict, "
            "reason and when it was decided. CSV on stdout by default. Follows the route's "
            "pages to the end; a walk cut short by --max-rows says so on stderr and exits 1."
        ),
    )
    add_project(parser, single=True)
    parser.add_argument(
        "--from",
        dest="since",
        metavar="TS",
        type=bounded_datetime("--from"),
        help="only signals whose bucket is at or after this RFC-3339 moment",
    )
    parser.add_argument(
        "--to",
        dest="until",
        metavar="TS",
        type=bounded_datetime("--to"),
        help="only signals whose bucket is at or before this RFC-3339 moment",
    )
    parser.add_argument(
        "--verdict",
        dest="verdict",
        metavar="KIND",
        action="append",
        choices=monitoring_api.VERDICT_KINDS,
        help=f"keep only this verdict (repeatable): {'|'.join(monitoring_api.VERDICT_KINDS)}",
    )
    parser.add_argument(
        "--format",
        dest="format",
        metavar="FORMAT",
        choices=FORMATS,
        default=FORMAT_CSV,
        help=(
            f"{'|'.join(FORMATS)} (default: {FORMAT_CSV}); json is one document, the same as --json"
        ),
    )
    parser.add_argument(
        "--max-rows",
        dest="max_rows",
        metavar="N",
        type=bounded_int("--max-rows", 1, MAX_ROWS_CEILING),
        default=DEFAULT_MAX_ROWS,
        help=(f"stop after this many rows (default: {DEFAULT_MAX_ROWS}); a walk cut short exits 1"),
    )
    add_json(parser)
    add_timeout(parser)
    parser.set_defaults(handler=run_export)


def run_summary(args: argparse.Namespace, config: Config) -> int:
    slug = require_single_project(args)
    as_json: bool = bool(args.as_json)
    base_url = require_base_url(config)
    human = sys.stderr if as_json else sys.stdout
    started = time.monotonic()
    generated_at = datetime.now(UTC)

    async def body(client: httpx.AsyncClient) -> tuple[Reader, JsonDict]:
        reader = Reader(client, base_url)
        summary = as_dict(
            await reader.send(monitoring_api.get_verdict_summary(slug, days=int(args.days)))
        )
        return reader, summary

    reader, summary = run_async(config, body, timeout=float(args.timeout))
    run = Run(
        instance=instance_of(config, base_url, "unknown"),
        generated_at=generated_at,
        duration_ms=int((time.monotonic() - started) * 1000),
        requests=reader.requests,
    )
    print(
        render_header("verdicts summary", base_url, config.sources.get("base_url", "unknown")),
        file=human,
    )
    print(file=human)
    print(render_verdict_summary(summary), file=human)
    if as_json:
        json.dump(verdicts_summary_document(run, slug, summary), sys.stdout)
        sys.stdout.write("\n")
    return EXIT_OK


def run_export(args: argparse.Namespace, config: Config) -> int:
    slug = require_single_project(args)
    since: datetime | None = args.since
    until: datetime | None = args.until
    if since is not None and until is not None and since > until:
        raise TriplConfigError("--from must not be later than --to.")
    as_json = bool(args.as_json) or args.format == FORMAT_JSON
    max_rows = int(args.max_rows)
    base_url = require_base_url(config)
    started = time.monotonic()
    generated_at = datetime.now(UTC)

    async def body(client: httpx.AsyncClient) -> tuple[Reader, JsonList, int, bool]:
        reader = Reader(client, base_url)
        rows: JsonList = []
        total = 0
        cursor: str | None = None
        while True:
            page = as_dict(
                await reader.send(
                    monitoring_api.list_labelled_signals(
                        slug,
                        since=to_rfc3339(since) if since is not None else None,
                        until=to_rfc3339(until) if until is not None else None,
                        verdict=list(args.verdict) if args.verdict else None,
                        cursor=cursor,
                        limit=monitoring_api.LABELLED_LIMIT_MAX,
                    )
                )
            )
            rows.extend(page_items(page))
            total = page_total(page) or len(rows)
            cursor = text_of(page, "next_cursor")
            if len(rows) >= max_rows:
                # The last page can overshoot too: a page is always a full one.
                cut = cursor is not None or len(rows) > max_rows
                return reader, rows[:max_rows], total, cut
            if cursor is None:
                return reader, rows, total, False

    reader, rows, total, truncated = run_async(config, body, timeout=float(args.timeout))
    run = Run(
        instance=instance_of(config, base_url, "unknown"),
        generated_at=generated_at,
        duration_ms=int((time.monotonic() - started) * 1000),
        requests=reader.requests,
    )
    # Stdout carries the data and nothing else; every human line is on stderr.
    print(
        render_header("verdicts export", base_url, config.sources.get("base_url", "unknown")),
        file=sys.stderr,
    )
    if as_json:
        json.dump(verdicts_export_document(run, slug, rows, total, truncated), sys.stdout)
        sys.stdout.write("\n")
    else:
        _write_csv(rows)
    print(f"exported {len(rows)} of {total} labelled signals.", file=sys.stderr)
    if truncated:
        print(
            f"INCOMPLETE: stopped at --max-rows {max_rows}; {total - len(rows)} more labelled "
            "signals were not exported. Raise --max-rows or narrow --from/--to/--verdict.",
            file=sys.stderr,
        )
        return EXIT_FAILURE
    return EXIT_OK


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: object) -> object:
    """Empty for null; a leading quote on text a spreadsheet would read as a formula."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _write_csv(rows: JsonList) -> None:
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(monitoring_api.LABELLED_SIGNAL_FIELDS)
    for row in rows:
        writer.writerow(
            [_csv_cell(row.get(field)) for field in monitoring_api.LABELLED_SIGNAL_FIELDS]
        )
