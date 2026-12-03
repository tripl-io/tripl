"""``tripl codegen`` and ``tripl export`` on a plan branch merged into current main.

What the CLI asks (``?merge_with_main=true`` on ``/plan/export``, only for an
open plan branch, as ``tripl check`` asks ``/plan/validate``), what it reads
back (the export's ``merged_with_main``) and says about it in text and JSON,
and what it does with an instance older than the parameter: the branch as it
stands, with a note, never a failure.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from tripl_cli.check.merged import MERGE_TIMEOUT_SECONDS
from tripl_cli.check.model import MergeConflict, MergedWithMain
from tripl_cli.cli import main
from tripl_cli.codegen import merged as codegen_merged

from .conftest import FakeInstance, make_branch
from .test_codegen_cmd import EXPORT_URL, MODEL, PLAN_HASH
from .test_codegen_cmd import repo as repo  # noqa: PLC0414 - fixture

USED: dict[str, Any] = {
    "used": True,
    "unavailable": None,
    "message": None,
    "behind_main": True,
    "main_hash": "5f0c" * 16,
    "conflicts": [],
}
CONFLICT: dict[str, Any] = {
    "entity_type": "event",
    "name": "home:open:card",
    "label": "home:open:card",
    "parent": "se",
    "field": "description",
    "kind": "changed_on_both",
    "taken": "branch",
    "stored_choice": False,
    "affects_check": False,
}


def _exporter(tripl_api: FakeInstance, merged: dict[str, Any] | None) -> Any:
    """The export route, saying ``merged`` when asked to merge (an older instance: None)."""

    def respond(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        body: dict[str, Any] = dict(
            MODEL, branch="checkout-redesign" if "branch" in params else "main"
        )
        if params.get("format") == "jsonschema":
            body = {"format": "jsonschema", "revision": MODEL["revision"], "schemas": {}}
        if merged is not None and params.get("merge_with_main") == "true":
            body["merged_with_main"] = merged
        return httpx.Response(200, json=body)

    return tripl_api.handler(EXPORT_URL, respond)


def test_codegen_asks_for_an_open_branch_merged_with_main(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api, {**USED, "conflicts": [CONFLICT]})
    assert main(["codegen", "--branch", "checkout-redesign", "--json"]) == 0
    params = route.calls.last.request.url.params
    assert (params["branch"], params["merge_with_main"]) == ("b-9f21", "true")
    captured = capsys.readouterr()
    assert (
        "Plan branch checkout-redesign: generated as it will be once merged into main "
        "(main changed since the branch opened)." in captured.err
    )
    assert (
        "Plan branch checkout-redesign and main both changed 1 field since the branch opened; "
        "this run generated the branch's version unless a choice is stored on the branch. "
        'Settle them in "Update from main" before the branch merges:' in captured.err
    )
    assert "  - event home:open:card in se: description" in captured.err
    merged = json.loads(captured.out)["plan_branch"]["merged_with_main"]
    assert (merged["used"], merged["behind_main"], merged["main_changed"]) == (True, True, False)
    assert merged["conflicts"][0]["field"] == "description"
    # The generated files name the plan the instance hashed, merged or not.
    header = (repo / "generated/swift/AppEvents.swift").read_text(encoding="utf-8")
    assert f"branch checkout-redesign, plan {PLAN_HASH}." in header


def test_a_branch_level_with_main_says_nothing(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    _exporter(tripl_api, {**USED, "behind_main": False})
    assert main(["codegen", "--branch", "checkout-redesign"]) == 0
    assert "Plan branch" not in capsys.readouterr().out


def test_an_older_instance_generates_the_branch_as_it_stands_and_says_so(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api, None)
    assert main(["codegen", "--branch-if-exists", "checkout-redesign", "--json"]) == 0
    assert route.calls.last.request.url.params["merge_with_main"] == "true"
    captured = capsys.readouterr()
    assert (
        "This instance cannot read plan branch checkout-redesign merged with main, so it was "
        "generated as it stands: if main changed since the branch opened, what main gained is "
        'missing. "Update from main" on the branch fixes that, or upgrade the instance.'
        in captured.err
    )
    merged = json.loads(captured.out)["plan_branch"]["merged_with_main"]
    assert (merged["used"], merged["unavailable"]) == (False, "server_too_old")


@pytest.mark.parametrize("status", ["merged", "closed"])
def test_an_ended_branch_is_not_asked_to_merge(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    status: str,
) -> None:
    tripl_api.branches("demo", [make_branch(status=status)])
    route = _exporter(tripl_api, USED)
    assert main(["codegen", "--branch", "checkout-redesign", "--json"]) == 0
    assert "merge_with_main" not in route.calls.last.request.url.params
    merged = json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"]
    assert (merged["used"], merged["unavailable"]) == (False, "branch_ended")


def test_main_is_not_asked_to_merge(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [])
    route = _exporter(tripl_api, USED)
    assert main(["codegen", "--branch-if-exists", "checkout-redesign", "--json"]) == 0
    assert "merge_with_main" not in route.calls.last.request.url.params
    assert "merged_with_main" not in json.loads(capsys.readouterr().out)["plan_branch"]
    assert main(["codegen"]) == 0
    assert "merge_with_main" not in route.calls.last.request.url.params


@pytest.mark.parametrize(
    ("argv", "read_timeout"),
    [
        # The merge reads the whole plan three times over: it waits longer than a plain read.
        (["codegen", "--branch", "checkout-redesign"], MERGE_TIMEOUT_SECONDS),
        (["codegen", "--branch", "checkout-redesign", "--timeout", "90"], 90.0),
        (
            ["export", "--format", "codegen_model", "--branch", "checkout-redesign"],
            MERGE_TIMEOUT_SECONDS,
        ),
        (
            [
                "export",
                "--format",
                "jsonschema",
                "--branch",
                "checkout-redesign",
                "--timeout",
                "90",
            ],
            90.0,
        ),
        # Nothing to merge: the default per-request timeout.
        (["codegen"], 10.0),
        (["export", "--format", "codegen_model"], 10.0),
    ],
)
def test_a_merged_read_waits_at_least_the_merge_timeout(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    argv: list[str],
    read_timeout: float,
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api, USED)
    out = ["--out", str(repo / "export")] if argv[0] == "export" else []
    assert main([*argv, *out]) == 0
    assert route.calls.last.request.extensions["timeout"]["read"] == read_timeout


def test_export_asks_for_the_merge_and_reports_it(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api, USED)
    out = repo / "export"
    args = ["export", "--format", "codegen_model", "--branch", "checkout-redesign"]
    assert main([*args, "--out", str(out), "--json"]) == 0
    assert route.calls.last.request.url.params["merge_with_main"] == "true"
    captured = capsys.readouterr()
    assert (
        "Plan branch checkout-redesign: exported as it will be once merged into main"
        in captured.err
    )
    assert json.loads(captured.out)["merged_with_main"]["used"] is True
    # The export file leaves the report out: main's hash moves with main, and the
    # same plan must write the same bytes.
    written = json.loads((out / "codegen_model.json").read_text(encoding="utf-8"))
    assert "merged_with_main" not in written
    assert written["plan_hash"] == PLAN_HASH

    # Printed to stdout, the export stays clean JSON: the notes go to stderr.
    _exporter(tripl_api, {**USED, "used": False, "unavailable": "no_base", "behind_main": None})
    assert main(args) == 0
    captured = capsys.readouterr()
    assert "merged_with_main" not in json.loads(captured.out)
    assert (
        "Plan branch checkout-redesign was exported as it stands, not merged with main: "
        "it has no record of the main it was opened from." in captured.err
    )


def test_export_without_a_branch_reports_no_merge(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _exporter(tripl_api, USED)
    out = repo / "export"
    assert main(["export", "--format", "jsonschema", "--out", str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["merged_with_main"] is None


def _merged(**overrides: Any) -> MergedWithMain:
    return MergedWithMain(**{"used": True, "behind_main": False, **overrides})


def test_lines_list_at_most_ten_conflicts_and_name_the_rest() -> None:
    conflicts = tuple(
        MergeConflict(
            entity_type="variable",
            name=f"kind_{n}",
            label=f"kind_{n}",
            field="allowed_values",
            kind="changed_on_both",
            taken="main" if n == 0 else "branch",
            stored_choice=n == 0,
        )
        for n in range(12)
    )
    said = codegen_merged.lines("b", _merged(conflicts=conflicts), verb="generated")
    assert said[0].startswith("Plan branch b and main both changed 12 fields")
    assert (
        said[1] == "  - variable kind_0: allowed_values (main's version, as chosen on the branch)"
    )
    assert said[-1] == "  - and 2 more (see --json)."
    assert len(said) == 12


@pytest.mark.parametrize(
    ("unavailable", "behind", "expected"),
    [
        ("main", None, None),
        ("branch_ended", None, None),
        (
            "incomplete_base",
            True,
            "Plan branch b was generated as it stands, not merged with main: it was opened "
            "before tripl kept a complete copy of the main it started from; a new branch with "
            "the same changes is merged with current main. Main changed since the branch "
            "opened, so what main gained is missing.",
        ),
        (
            "something_new",
            False,
            "Plan branch b was generated as it stands, not merged with main: The instance's "
            "own words.",
        ),
    ],
)
def test_lines_say_why_a_branch_was_read_as_it_stands(
    unavailable: str, behind: bool | None, expected: str | None
) -> None:
    merged = _merged(
        used=False,
        unavailable=unavailable,
        behind_main=behind,
        message="The instance's own words.",
    )
    assert codegen_merged.lines("b", merged, verb="generated") == (
        [] if expected is None else [expected]
    )
