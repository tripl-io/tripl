"""A plan-branch run judged against the branch merged into current main.

What the CLI asks (``?merge_with_main=true``, only for an open working branch),
what it reads back (``plan.merged_with_main``) and says about it in text,
JSON, Markdown and SARIF, and what it does with an instance older than the
merge: the branch as it stands, and one read of the branch's diff to say
whether main moved since it opened.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from tripl_cli.check import merged as merged_mod
from tripl_cli.check.model import MergeConflict, MergedWithMain
from tripl_cli.cli import main

from .conftest import API_BASE, FakeInstance, make_branch
from .test_check_cmd import MERGED, VALIDATE_URL, _respond
from .test_check_cmd import repo as repo  # noqa: PLC0414 - fixture

MAIN_ROW = make_branch("b-main", name="main", kind="main", status="merged")
DIFF_URL = f"{API_BASE}/projects/demo/branches/b-9f21/diff"
BRANCH = ["check", "--branch", "checkout-redesign"]


def _based(**overrides: Any) -> dict[str, Any]:
    """The working branch, opened from a recorded revision of main."""
    return {**make_branch(**overrides), "base_revision_id": "rev-base"}


def _answering(merged: dict[str, Any] | None) -> Callable[[httpx.Request], httpx.Response]:
    """The synthetic validator, saying ``merged`` about the merge (an older instance: None)."""

    def respond(request: httpx.Request) -> httpx.Response:
        answer = json.loads(_respond(request).content)
        answer.pop("plan", None)
        if merged is not None and request.url.params.get("merge_with_main") == "true":
            answer["plan"] = {"revision": None, "plan_hash": None, "merged_with_main": merged}
        return httpx.Response(200, json=answer)

    return respond


def _conflict(index: int = 0, **overrides: Any) -> dict[str, Any]:
    return {
        "entity_type": "variable",
        "name": f"item_kind_{index}",
        "label": f"item_kind_{index}",
        "parent": None,
        "field": "allowed_values",
        "kind": "changed_on_both",
        "taken": "branch",
        "stored_choice": False,
        "affects_check": True,
        **overrides,
    }


@pytest.fixture
def branch(tripl_api: FakeInstance) -> None:
    tripl_api.branches("demo", [MAIN_ROW, _based()])


def _validate(tripl_api: FakeInstance, merged: dict[str, Any] | None) -> Any:
    return tripl_api.handler(VALIDATE_URL, _answering(merged), method="POST")


# --- what is asked ------------------------------------------------------------------------------
def test_an_open_branch_is_validated_merged_with_main_with_a_longer_timeout(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    route = _validate(tripl_api, MERGED)
    diff = tripl_api.handler(DIFF_URL, lambda request: httpx.Response(500))
    assert main([*BRANCH, "--json"]) == 0
    [call] = route.calls
    assert call.request.url.params["branch"] == "b-9f21"
    assert call.request.url.params["merge_with_main"] == "true"
    # The merge reads the whole plan three times over: it waits longer than a plain read.
    assert call.request.extensions["timeout"]["read"] == merged_mod.MERGE_TIMEOUT_SECONDS
    assert not diff.called
    captured = capsys.readouterr()
    assert json.loads(captured.out)["plan_branch"]["merged_with_main"] == {
        "used": True,
        "unavailable": None,
        "message": None,
        "behind_main": False,
        "main_changed": False,
        "conflicts": [],
    }
    # Not behind main, no conflict: the branch was checked as main will hold it, nothing to say.
    assert "merged" not in captured.err


def test_a_larger_timeout_still_wins(
    repo: Path, tripl_api: FakeInstance, branch: None, configured_env: None
) -> None:
    route = _validate(tripl_api, MERGED)
    assert main([*BRANCH, "--timeout", "90"]) == 0
    assert route.calls.last.request.extensions["timeout"]["read"] == 90.0


@pytest.mark.parametrize(
    "argv",
    [
        ["check"],
        ["check", "--branch", "main"],
        ["check", "--branch-if-exists", "feature/login"],
    ],
)
def test_main_is_never_asked_to_merge(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    route = _validate(tripl_api, None)
    diff = tripl_api.handler(DIFF_URL, lambda request: httpx.Response(500))
    assert main([*argv, "--json"]) == 0
    assert "merge_with_main" not in route.calls.last.request.url.params
    # The default per-request timeout.
    assert route.calls.last.request.extensions["timeout"]["read"] == 10.0
    assert not diff.called
    document = json.loads(capsys.readouterr().out)
    assert "merged_with_main" not in (document["plan_branch"] or {})


def test_a_run_that_sends_nothing_reads_no_diff(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    route = _validate(tripl_api, None)
    diff = tripl_api.handler(DIFF_URL, lambda request: httpx.Response(500))
    (repo / "empty.ndjson").write_text("", encoding="utf-8")
    argv = [*BRANCH, "--payloads", str(repo / "empty.ndjson"), "--allow-empty", "--json"]
    assert main(argv) == 0
    assert not route.called
    assert not diff.called
    assert json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"] is None


# --- what a current instance says ---------------------------------------------------------------
def test_a_branch_behind_main_says_it_was_checked_merged(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _validate(tripl_api, {**MERGED, "behind_main": True})
    assert main(BRANCH) == 0
    assert (
        "Plan branch checkout-redesign: checked as it will be once merged into main "
        "(main changed since the branch opened)."
    ) in capsys.readouterr().out
    assert main([*BRANCH, "--json"]) == 0
    merged = json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"]
    assert (merged["used"], merged["behind_main"]) == (True, True)


def test_conflicts_are_listed_up_to_ten_and_all_in_json(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conflicts = [_conflict(index) for index in range(12)]
    conflicts += [
        _conflict(
            20, entity_type="event_type", label="se", field="description", affects_check=False
        ),
    ]
    _validate(tripl_api, {**MERGED, "conflicts": conflicts})
    assert main(BRANCH) == 0
    out = capsys.readouterr().out
    assert (
        "Plan branch checkout-redesign and main both changed 13 fields since the branch "
        "opened, 12 read by this check, which used the branch's version unless a choice is "
        'stored on the branch; settle them in "Update from main" before the branch merges:'
    ) in out
    assert "  - variable item_kind_0: allowed_values\n" in out
    assert "  - variable item_kind_9: allowed_values\n" in out
    assert "item_kind_10" not in out
    assert "  - and 2 more (see --format json)." in out
    # One that cannot change a verdict is counted, not listed.
    assert "description" not in out
    assert main([*BRANCH, "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"]["conflicts"]
    assert listed == conflicts


def test_each_kind_of_conflict_reads_in_words(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conflicts = [
        _conflict(
            entity_type="field_definition",
            label="category",
            parent="se",
            field="enum_options",
            taken="main",
            stored_choice=True,
        ),
        _conflict(entity_type="event", label="trial_started", field="@presence", kind="presence"),
        _conflict(
            entity_type="event", label="promo", field="name", kind="identity_clash", taken="both"
        ),
        # The merge keeps main's status where the branch archived the event or
        # set a lower one, whatever was chosen.
        _conflict(entity_type="event", label="checkout", field="status", taken="main"),
    ]
    _validate(tripl_api, {**MERGED, "conflicts": conflicts})
    assert main(BRANCH) == 0
    out = capsys.readouterr().out
    assert "both changed 4 fields since the branch opened, all read by this check" in out
    assert "  - event checkout: status (main's version: the merge keeps main's status)\n" in out
    assert (
        "  - field definition category in se: enum_options "
        "(main's version, as chosen on the branch)\n"
    ) in out
    assert "  - event trial_started: deleted on one side, changed on the other\n" in out
    assert "  - event promo: has the same name as a row main added (both kept)\n" in out


def test_conflicts_no_verdict_reads_are_one_line(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conflict = _conflict(field="description", affects_check=False)
    _validate(tripl_api, {**MERGED, "conflicts": [conflict]})
    assert main(BRANCH) == 0
    assert (
        "Plan branch checkout-redesign and main both changed 1 field since the branch "
        'opened, none that this check reads; settle them in "Update from main" before the '
        "branch merges (see --format json)."
    ) in capsys.readouterr().out


@pytest.mark.parametrize(
    ("reason", "message", "said"),
    [
        (
            "incomplete_base",
            None,
            "it was opened before tripl kept a complete copy of the main it started from; a "
            "new branch with the same changes is checked against current main. Main changed "
            "since the branch opened, so what main gained can show up here as errors.",
        ),
        ("no_base", None, "it has no record of the main it was opened from."),
        (
            "update_blocked",
            "Two rows share one name.",
            "main changed a row the branch holds more than once under one name; resolve that "
            'in "Update from main". Main changed since the branch opened',
        ),
        ("something_new", "The instance's own words.", "The instance's own words."),
    ],
)
def test_an_instance_that_could_not_merge_says_why(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    reason: str,
    message: str | None,
    said: str,
) -> None:
    behind = None if reason == "no_base" or reason == "something_new" else True
    answer = {
        **MERGED,
        "used": False,
        "unavailable": reason,
        "message": message,
        "behind_main": behind,
        "main_hash": None,
    }
    _validate(tripl_api, answer)
    assert main(BRANCH) == 0
    out = capsys.readouterr().out
    assert "Plan branch checkout-redesign was checked as it stands, not merged with main: " in out
    assert said in out
    assert main([*BRANCH, "--json"]) == 0
    merged = json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"]
    assert (merged["used"], merged["unavailable"], merged["message"], merged["behind_main"]) == (
        False,
        reason,
        message,
        behind,
    )


# --- an older instance --------------------------------------------------------------------------
def test_an_older_instance_on_a_branch_behind_main_says_update_from_main(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    route = _validate(tripl_api, None)
    diff = tripl_api.handler(
        DIFF_URL, lambda request: httpx.Response(200, json={"behind_base": True, "entries": []})
    )
    assert main(BRANCH) == 0
    # Asked, ignored: the verdicts are the branch's as it stands, exactly as before.
    assert route.calls.last.request.url.params["merge_with_main"] == "true"
    assert diff.call_count == 1
    assert (
        "Plan branch checkout-redesign is behind main, and this instance cannot check a branch "
        "merged with main: what main gained since the branch opened can show up here as "
        'errors. "Update from main" on the branch fixes that, or upgrade the instance.'
    ) in capsys.readouterr().out
    assert main([*BRANCH, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"] == {
        "used": False,
        "unavailable": "server_too_old",
        "message": None,
        "behind_main": True,
        "main_changed": False,
        "conflicts": [],
    }


def test_an_older_instance_on_a_current_branch_says_nothing(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _validate(tripl_api, None)
    tripl_api.handler(
        DIFF_URL, lambda request: httpx.Response(200, json={"behind_base": False, "entries": []})
    )
    assert main([*BRANCH, "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["plan_branch"]["merged_with_main"]["behind_main"] is False
    assert "Update from main" not in captured.err


@pytest.mark.parametrize(
    "diff",
    [
        httpx.Response(404, json={"detail": "Not Found"}),
        httpx.Response(503, json={"detail": "down"}),
        # A branch with no recorded base: its diff cannot see main move.
        httpx.Response(200, json={"behind_base": False, "entries": []}),
    ],
)
def test_an_older_instance_whose_diff_says_nothing_makes_no_claim(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    diff: httpx.Response,
) -> None:
    tripl_api.branches("demo", [MAIN_ROW, make_branch()])
    _validate(tripl_api, None)
    tripl_api.handler(DIFF_URL, lambda request: diff)
    # The verdicts stand whatever the diff did.
    assert main(BRANCH) == 0
    assert (
        "This instance cannot check plan branch checkout-redesign merged with main, so it was "
        "checked as it stands: if main changed since the branch opened, what main gained can "
        'show up here as errors. "Update from main" on the branch fixes that, or upgrade the '
        "instance."
    ) in capsys.readouterr().out
    assert main([*BRANCH, "--json"]) == 0
    merged = json.loads(capsys.readouterr().out)["plan_branch"]["merged_with_main"]
    assert (merged["unavailable"], merged["behind_main"]) == ("server_too_old", None)


# --- the other formats --------------------------------------------------------------------------
def test_markdown_and_sarif_carry_it(
    repo: Path,
    tripl_api: FakeInstance,
    branch: None,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _validate(tripl_api, {**MERGED, "behind_main": True, "conflicts": [_conflict()]})
    assert main([*BRANCH, "--format", "markdown"]) == 0
    out = capsys.readouterr().out
    assert (
        "Plan branch `checkout-redesign`: checked as it will be once merged into main "
        "(main changed since the branch opened).\n\n"
        "Plan branch `checkout-redesign` and main both changed 1 field"
    ) in out
    assert "  - variable `item_kind_0`: allowed_values\n\n" in out
    assert main([*BRANCH, "--format", "sarif"]) == 0
    properties = json.loads(capsys.readouterr().out)["runs"][0]["properties"]
    assert properties["mergedWithMain"]["used"] is True
    assert properties["mergedWithMain"]["conflicts"][0]["name"] == "item_kind_0"


# --- reading the answers ------------------------------------------------------------------------
def test_batches_judged_against_different_mains_are_noted() -> None:
    first = {"merged_with_main": {**MERGED, "main_hash": "aaa"}}
    second = {"merged_with_main": {**MERGED, "main_hash": "bbb"}}
    merged = merged_mod.read([first, second])
    assert merged is not None and merged.main_changed
    assert merged_mod.lines("b", merged) == [
        "Main changed while this run was checking, so not every call was judged against the "
        "same main; run it again for one verdict."
    ]
    same = merged_mod.read([first, first])
    assert same is not None and not same.main_changed


def test_a_batch_merged_differently_from_the_first_is_noted() -> None:
    """An "unavailable" answer names no hash of main; its outcome still differs."""
    merged_batch = {"merged_with_main": {**MERGED, "main_hash": "aaa"}}
    blocked = {
        "merged_with_main": {
            "used": False,
            "unavailable": "update_blocked",
            "message": "Main changed a row the branch holds twice.",
            "behind_main": True,
            "main_hash": None,
            "conflicts": [],
        }
    }
    for batches in ([merged_batch, blocked], [blocked, merged_batch]):
        merged = merged_mod.read(batches)
        assert merged is not None and merged.main_changed, batches
        assert merged_mod.lines("b", merged)[-1] == (
            "Main changed while this run was checking, so not every call was judged against the "
            "same main; run it again for one verdict."
        )
    other_reason = {
        "merged_with_main": {**blocked["merged_with_main"], "unavailable": "incomplete_base"}
    }
    changed = merged_mod.read([blocked, other_reason])
    assert changed is not None and changed.main_changed
    steady = merged_mod.read([blocked, blocked])
    assert steady is not None and not steady.main_changed


def test_an_answer_without_the_key_is_an_older_instance() -> None:
    assert merged_mod.read([]) is None
    assert merged_mod.read([{}, {"revision": None}]) is None
    assert merged_mod.read([{"merged_with_main": None}]) is None


def test_a_conflict_missing_optional_keys_reads_with_defaults() -> None:
    merged = merged_mod.read(
        [{"merged_with_main": {"used": True, "conflicts": [{"name": "x", "field": "f"}, "junk"]}}]
    )
    assert merged == MergedWithMain(
        used=True,
        conflicts=(
            MergeConflict(entity_type="", name="x", label="x", field="f", kind="", taken=""),
        ),
    )
