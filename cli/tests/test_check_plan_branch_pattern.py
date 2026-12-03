"""``plan_branch_pattern``: the plan branch named by the tracker key inside a git branch name.

``feature/ABC-123_new-paywall`` asks for plan branch ``ABC-123`` once the
pattern ``[A-Z]+-[0-9]+`` is set: as ``--plan-branch-pattern``,
``TRIPL_PLAN_BRANCH_PATTERN`` or ``plan_branch_pattern`` in the check config.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tripl_cli.check.config import load
from tripl_cli.cli import main
from tripl_cli.errors import TriplConfigError
from tripl_cli.plan_branch_pattern import MAX_NAME, apply_pattern
from tripl_cli.render import plan_branch_note

from .conftest import FakeInstance, make_branch
from .test_check_cmd import CONFIG, _write
from .test_check_cmd import repo as repo  # noqa: PLC0414 - the fixture
from .test_check_cmd import validator as validator  # noqa: PLC0414 - the fixture

JIRA = "[A-Z]+-[0-9]+"
GIT_BRANCH = "feature/ABC-123_new-paywall"
KEYED = make_branch("b-abc", name="ABC-123")


# --- the pattern itself -------------------------------------------------------------
@pytest.mark.parametrize(
    ("pattern", "name", "found"),
    [
        (JIRA, GIT_BRANCH, "ABC-123"),
        (JIRA, "ABC-123", "ABC-123"),
        # The first match.
        (JIRA, "fix/ABC-1-and-DEF-2", "ABC-1"),
        # Group 1 when the pattern has a group.
        (r"^[a-z]+/([A-Z]+-[0-9]+)", GIT_BRANCH, "ABC-123"),
        (r"(?i)abc-[0-9]+", "fix/abc-123-crash", "abc-123"),
        (JIRA, "feature/login", None),
        # An empty match names no branch.
        ("x*", "feature/login", None),
        # A group that took no part names no branch either.
        ("(x)?login", "feature/login", None),
    ],
)
def test_the_pattern_finds_the_plan_branch_name(pattern: str, name: str, found: str | None) -> None:
    assert apply_pattern(re.compile(pattern), name).match == found


def test_a_name_too_long_to_be_a_branch_is_not_matched() -> None:
    assert apply_pattern(re.compile(JIRA), "ABC-1" + "x" * MAX_NAME).match is None


# --- a run ----------------------------------------------------------------------------
@pytest.mark.parametrize("given_by", ["flag", "environment", "config"])
def test_the_key_in_the_git_branch_name_finds_the_plan_branch(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    given_by: str,
) -> None:
    tripl_api.branches("demo", [make_branch(), KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", GIT_BRANCH)
    flags: list[str] = []
    if given_by == "flag":
        flags = ["--plan-branch-pattern", JIRA]
    elif given_by == "environment":
        monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", JIRA)
    else:
        _write(repo, {".tripl/check.yml": CONFIG + f"plan_branch_pattern: '{JIRA}'\n"})
    assert main(["check", *flags, "--json"]) == 0
    assert validator.calls.last.request.url.params["branch"] == "b-abc"
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["branch"] == {"id": "b-abc", "name": "ABC-123"}
    assert document["plan_branch"] == {
        "requested": "ABC-123",
        "status": "draft",
        "used": "branch",
        "pattern": {"pattern": JIRA, "name": GIT_BRANCH, "match": "ABC-123"},
        "merged_with_main": {
            "used": True,
            "unavailable": None,
            "message": None,
            "behind_main": False,
            "main_changed": False,
            "conflicts": [],
        },
    }
    assert (
        f"Plan branch pattern {JIRA} found ABC-123 in {GIT_BRANCH}: used plan branch ABC-123."
        in captured.err
    )


def test_the_pattern_applies_to_the_branch_if_exists_flag_and_config_key(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
) -> None:
    tripl_api.branches("demo", [KEYED])
    assert main(["check", "--branch-if-exists", GIT_BRANCH, "--plan-branch-pattern", JIRA]) == 0
    assert validator.calls.last.request.url.params["branch"] == "b-abc"
    _write(
        repo,
        {
            ".tripl/check.yml": CONFIG
            + f"branch_if_exists: {GIT_BRANCH}\nplan_branch_pattern: '{JIRA}'\n"
        },
    )
    assert main(["check"]) == 0
    assert validator.calls.last.request.url.params["branch"] == "b-abc"


def test_a_lower_case_key_finds_the_one_plan_branch_named_in_upper_case(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "fix/abc-123-crash")
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", "(?i)abc-[0-9]+")
    assert main(["check", "--json"]) == 0
    assert validator.calls.last.request.url.params["branch"] == "b-abc"
    captured = capsys.readouterr()
    plan_branch = json.loads(captured.out)["plan_branch"]
    assert plan_branch["requested"] == "ABC-123"
    assert plan_branch["pattern"]["match"] == "abc-123"
    assert "found abc-123 in fix/abc-123-crash: used plan branch ABC-123." in captured.err


def test_an_exact_name_wins_over_one_that_differs_in_case(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tripl_api.branches("demo", [KEYED, make_branch("b-low", name="abc-123")])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "fix/abc-123-crash")
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", "(?i)abc-[0-9]+")
    assert main(["check"]) == 0
    assert validator.calls.last.request.url.params["branch"] == "b-low"


def test_without_a_pattern_the_name_is_still_matched_exactly(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "abc-123")
    assert main(["check", "--json"]) == 0
    assert "branch" not in validator.calls.last.request.url.params
    assert json.loads(capsys.readouterr().out)["plan_branch"] == {
        "requested": "abc-123",
        "status": None,
        "used": "main",
    }


def test_no_match_reads_main_and_says_so_without_asking_for_branches(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = tripl_api.branches("demo", [KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "feature/login")
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", JIRA)
    assert main(["check", "--json"]) == 0
    assert not listing.called
    assert "branch" not in validator.calls.last.request.url.params
    captured = capsys.readouterr()
    assert json.loads(captured.out)["plan_branch"] == {
        "requested": "feature/login",
        "status": None,
        "used": "main",
        "pattern": {"pattern": JIRA, "name": "feature/login", "match": None},
    }
    assert f"Plan branch pattern {JIRA} matched nothing in feature/login: used the main plan." in (
        captured.err
    )


@pytest.mark.parametrize(
    ("branches", "line"),
    [
        ([], "plan branch ABC-123 not found, used the main plan."),
        (
            [make_branch("b-abc", name="ABC-123", status="merged")],
            "plan branch ABC-123 is merged, used the main plan.",
        ),
    ],
)
def test_a_found_name_no_open_branch_has_reads_main_and_says_so(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    branches: list[dict[str, Any]],
    line: str,
) -> None:
    tripl_api.branches("demo", branches)
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", GIT_BRANCH)
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", JIRA)
    assert main(["check"]) == 0
    assert "branch" not in validator.calls.last.request.url.params
    assert f"Plan branch pattern {JIRA} found ABC-123 in {GIT_BRANCH}: {line}" in (
        capsys.readouterr().out
    )


def test_the_markdown_summary_carries_the_line(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [KEYED])
    flags = ["--branch-if-exists", GIT_BRANCH, "--plan-branch-pattern", JIRA]
    assert main(["check", *flags, "--format", "markdown"]) == 0
    assert f"found ABC-123 in {GIT_BRANCH}: used plan branch ABC-123." in capsys.readouterr().out


def test_branch_stays_exact(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", JIRA)
    assert main(["check", "--branch", GIT_BRANCH]) == 2
    assert f"no branch matches '{GIT_BRANCH}'" in capsys.readouterr().err
    _write(repo, {".tripl/check.yml": CONFIG + f"branch: {GIT_BRANCH}\n"})
    assert main(["check"]) == 2
    assert not validator.called


def test_an_empty_variable_sets_no_pattern(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tripl_api.branches("demo", [make_branch(name=GIT_BRANCH)])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", GIT_BRANCH)
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", " ")
    assert main(["check"]) == 0
    assert validator.calls.last.request.url.params["branch"] == "b-9f21"


def test_a_pattern_with_no_branch_asked_for_changes_nothing(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = tripl_api.branches("demo", [KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", JIRA)
    assert main(["check", "--json"]) == 0
    assert not listing.called
    assert json.loads(capsys.readouterr().out)["plan_branch"] is None


# --- refusals ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("flags", "env", "reason"),
    [
        (["--plan-branch-pattern", "ABC-("], {}, "--plan-branch-pattern: 'ABC-(' is not a regular"),
        ([], {"TRIPL_PLAN_BRANCH_PATTERN": "ABC-("}, "TRIPL_PLAN_BRANCH_PATTERN: 'ABC-(' is not"),
        (["--plan-branch-pattern", JIRA, "--branch", "x"], {}, "--branch is matched exactly"),
        (["--plan-branch-pattern", JIRA, "--list"], {}, "drop --plan-branch-pattern"),
    ],
)
def test_a_pattern_that_cannot_be_used_is_refused_before_any_request(
    repo: Path,
    tripl_api: FakeInstance,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    env: dict[str, str],
    reason: str,
) -> None:
    listing = tripl_api.branches("demo", [KEYED])
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", GIT_BRANCH)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert main(["check", *flags]) == 2
    assert reason in capsys.readouterr().err
    assert not listing.called
    assert not validator.called


def test_an_invalid_pattern_in_the_config_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "check.yml"
    path.write_text("project: demo\nplan_branch_pattern: 'ABC-('\n", encoding="utf-8")
    with pytest.raises(TriplConfigError, match="plan_branch_pattern: 'ABC-\\(' is not a regular"):
        load(path)


def test_the_config_key_is_compiled(tmp_path: Path) -> None:
    path = tmp_path / "check.yml"
    path.write_text(f"project: demo\nplan_branch_pattern: '{JIRA}'\n", encoding="utf-8")
    pattern = load(path).plan_branch_pattern
    assert pattern is not None
    assert pattern.pattern == JIRA


# --- codegen and export read it as check does ----------------------------------------
def test_codegen_refuses_the_flag_beside_a_saved_model(
    repo: Path, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(repo, {"model.json": "{}"})
    assert main(["codegen", "--model", "model.json", "--plan-branch-pattern", JIRA]) == 2
    assert "drop --plan-branch-pattern" in capsys.readouterr().err


# --- the docs ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "page", ["website/docs/run/cli.md", "website/docs/integrate/tripl-check.md"]
)
def test_the_lines_the_docs_show_are_the_lines_a_run_prints(page: str) -> None:
    text = (Path(__file__).resolve().parents[2] / page).read_text(encoding="utf-8")
    found = apply_pattern(re.compile(JIRA), GIT_BRANCH)
    missed = apply_pattern(re.compile(JIRA), "feature/login")
    shown = [
        plan_branch_note("ABC-123", "draft", used_main=False, pattern=found),
        plan_branch_note("ABC-123", None, used_main=True, pattern=found),
        plan_branch_note("feature/login", None, used_main=True, pattern=missed),
    ]
    for line in shown:
        assert line is not None
        assert f"\n{line}\n" in text


def _exit_2_clause(lead: str) -> str:
    """The clause of ``run/cli.md``'s exit-code 2 row that ``lead`` opens."""
    text = (Path(__file__).resolve().parents[2] / "website/docs/run/cli.md").read_text(
        encoding="utf-8"
    )
    row = next(line for line in text.splitlines() if line.startswith("| **2** |"))
    start = row.index(lead)
    end = row.index("adds:", start + len(lead))
    return row[start:end]


def test_the_exit_2_row_lists_the_flag_check_list_refuses() -> None:
    assert "`--plan-branch-pattern`" in _exit_2_clause("`check --list` adds:")


def test_the_exit_2_row_lists_the_refusals_codegen_gained() -> None:
    clause = _exit_2_clause("`codegen` adds:")
    assert "`--model` with `--branch` or `--plan-branch-pattern`" in clause
    assert "`TRIPL_PLAN_BRANCH_PATTERN` or `plan_branch_pattern`) that is not a regular" in clause
    assert "`--plan-branch-pattern` beside `--branch`" in clause
