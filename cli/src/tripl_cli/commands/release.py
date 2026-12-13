"""``tripl release scorecard`` - did the events a release shipped arrive?

A group with one verb for now, by the grammar in ``commands/__init__.py``
(``releases`` the noun would also carry the listing, which is read in the app).

The scorecard is computed by the server from stored scan data; this command
asks for it and prints it. With ``--fail-on missing`` the exit code becomes a
release gate: 3 when any event is *missing*, meaning the release has been live
for at least 24 hours (by the scan's newest data) and the event has no count in
that version. Only ``missing`` can fail the gate: ``too early``, ``arrived late``
and the contract notes are information, never a verdict, because a run of this
command at deploy time is expected to see events that have not arrived yet.

Setting a branch's target version is not here. Like merge and revert, it stays
in the tripl UI and the API (``api/branches.py`` says why).
"""

from __future__ import annotations

import argparse
import json
import sys

import httpx

from tripl_cli.api import releases as releases_api
from tripl_cli.commands import (
    add_json,
    add_project,
    add_timeout,
    bounded_text,
    group_help,
    require_single_project,
)
from tripl_cli.commands._plan import begin, resolve_branch
from tripl_cli.config import Config
from tripl_cli.errors import EXIT_CHECKS_FAILED, EXIT_OK
from tripl_cli.model import JsonDict, as_dict, as_list, int_of, text_of
from tripl_cli.render import columns, render_header
from tripl_cli.runner import run_async

FAIL_ON_CHOICES = ("missing",)


def register(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    parser = subparsers.add_parser(
        "release",
        parents=[parent],
        help="check that the events a release shipped arrived",
        description=(
            "Read how a released app version is doing against the plan changes that "
            "ship in it. Needs a tk_r_ key. Setting a branch's target version is not "
            "available here - that stays in the tripl UI and the API."
        ),
    )
    verbs = parser.add_subparsers(dest="release_command", metavar="<verb>")
    _register_scorecard(verbs, parent)
    parser.set_defaults(handler=group_help(parser))


def _register_scorecard(
    verbs: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    parser = verbs.add_parser(
        "scorecard",
        parents=[parent],
        help="per-event verdicts for one app version, optionally as a release gate",
        description=(
            "Print the release scorecard for an app version: the release status per scan "
            "(not seen, rolling out, live, test build) and, for each event the branches "
            "that ship in it added or changed, whether it arrived, arrived late, is too "
            "early to tell, or is missing. Everything comes from stored scan data, so the "
            "command sends no warehouse query. Versions are matched after normalising, so "
            "6.21 finds 6.21.0 and v6.21.0. With --fail-on missing the exit code is 3 when "
            "any event is missing."
        ),
    )
    parser.add_argument(
        "version",
        metavar="<version>",
        type=bounded_text("<version>", 1, releases_api.VERSION_MAX_LENGTH),
        help="the app version to check, e.g. 6.21.0",
    )
    add_project(parser, single=True)
    parser.add_argument(
        "--branch",
        dest="branch",
        metavar="NAME",
        help="only the events this plan branch shipped; name or id, matched exactly",
    )
    parser.add_argument(
        "--fail-on",
        dest="fail_on",
        metavar="missing",
        choices=FAIL_ON_CHOICES,
        help="exit 3 when any event has this verdict (only 'missing' is accepted)",
    )
    add_json(parser)
    add_timeout(parser)
    parser.set_defaults(handler=run_scorecard)


def run_scorecard(args: argparse.Namespace, config: Config) -> int:
    slug = require_single_project(args)
    version: str = args.version
    selector: str | None = args.branch
    context = begin(config)

    async def body(client: httpx.AsyncClient) -> JsonDict:
        reader = context.reader(client)
        branch_id: str | None = None
        if selector is not None:
            branch = await resolve_branch(reader, slug, selector)
            branch_id = branch.id
        return as_dict(
            await reader.send(releases_api.get_scorecard(slug, version, branch_id=branch_id))
        )

    document = run_async(config, body, timeout=float(args.timeout))
    as_json = bool(args.as_json)
    stream = sys.stderr if as_json else sys.stdout
    source = config.sources.get("base_url", "unknown")
    print(render_header("release scorecard", context.base_url, source), file=stream)
    print(file=stream)
    print(render_scorecard(document), file=stream)
    if as_json:
        json.dump(document, sys.stdout)
        sys.stdout.write("\n")
    if args.fail_on == "missing" and missing_count(document) > 0:
        return EXIT_CHECKS_FAILED
    return EXIT_OK


def missing_count(document: JsonDict) -> int:
    return int_of(as_dict(document.get("totals")), "missing")


def _one_line(value: str | None, fallback: str) -> str:
    """Names are user text: drop control characters, collapse whitespace to one space."""
    printable = "".join(c for c in (value or "") if c.isprintable() or c.isspace())
    return " ".join(printable.split()) or fallback


def render_scorecard(document: JsonDict) -> str:
    status = (text_of(document, "status") or "unknown").replace("_", " ")
    lines = [f"version {_one_line(text_of(document, 'version'), '?')}: {status}"]
    for scan in as_list(document.get("scans")):
        scan_status = (text_of(scan, "status") or "unknown").replace("_", " ")
        lines.append(f"  scan {_one_line(text_of(scan, 'scan_name'), '(unnamed)')}: {scan_status}")
    for warning in as_list(document.get("warnings")):
        lines.append(f"note: {_one_line(text_of(warning, 'message'), '')}")
    events = as_list(document.get("events"))
    if not events:
        lines.append("")
        lines.append("no events to list")
        return "\n".join(lines)
    rows = [["event", "verdict", "in code"]]
    for event in events:
        type_name = text_of(event, "event_type_name")
        name = _one_line(text_of(event, "name"), "(unnamed)")
        label = f"{_one_line(type_name, '')}:{name}" if type_name else name
        in_code = as_list(event.get("in_code"))
        where = (
            f"{_one_line(text_of(in_code[0], 'path'), '?')}:{int_of(in_code[0], 'line')}"
            if in_code
            else ""
        )
        verdict = (text_of(event, "verdict") or "unknown").replace("_", " ")
        rows.append([label, "removed" if event.get("deleted") else verdict, where])
    lines.append("")
    lines.extend(columns(rows))
    totals = as_dict(document.get("totals"))
    lines.append("")
    lines.append(
        f"{int_of(totals, 'events')} events: {int_of(totals, 'arrived')} arrived, "
        f"{int_of(totals, 'arrived_late')} arrived late, {int_of(totals, 'too_early')} too early, "
        f"{int_of(totals, 'missing')} missing"
    )
    broken = int_of(totals, "breaks_contract")
    if broken:
        lines.append(
            f"{broken} with open contract findings (informational, may predate the release)"
        )
    return "\n".join(lines)
