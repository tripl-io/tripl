"""``tripl release scorecard VERSION``: the gate, the filter and the document."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tripl_cli.cli import main

from .conftest import FakeInstance, make_branch


def _event(
    name: str, verdict: str, *, in_code: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "event_id": f"id-{name}",
        "event_type_name": "checkout",
        "name": name,
        "deleted": False,
        "branch_id": "b-1",
        "verdict": verdict,
        "cells": [],
        "in_code": in_code or [],
        "contract": [],
    }


def _scorecard(**totals: int) -> dict[str, Any]:
    base = {
        "events": 0,
        "arrived": 0,
        "arrived_late": 0,
        "too_early": 0,
        "missing": 0,
        "not_in_scan": 0,
        "unknown": 0,
        "breaks_contract": 0,
    }
    base.update(totals)
    return {
        "version": "6.21.0",
        "status": "live",
        "live_since": None,
        "scans": [{"scan_name": "app", "status": "live"}],
        "branches": [],
        "events": [
            _event("started", "arrived"),
            _event(
                "paid", "missing", in_code=[{"path": "src/pay.swift", "line": 9, "status": "ok"}]
            ),
        ],
        "totals": base,
        "warnings": [{"code": "never_seen", "message": "Nothing yet."}],
        "markdown": None,
    }


def test_prints_verdicts_and_sends_the_version_as_a_query_parameter(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    route = tripl_api.scorecard("prod", _scorecard(events=2, arrived=1, missing=1))

    assert main(["release", "scorecard", "6.21.0+456", "--project", "prod"]) == 0

    assert route.calls.last.request.url.params["version"] == "6.21.0+456"
    out = capsys.readouterr().out
    assert "version 6.21.0: live" in out
    assert "checkout:paid" in out
    assert "src/pay.swift:9" in out
    assert "2 events: 1 arrived, 0 arrived late, 0 too early, 1 missing" in out


def test_fail_on_missing_exits_3_only_when_something_is_missing(
    tripl_api: FakeInstance, configured_env: None
) -> None:
    tripl_api.scorecard("prod", _scorecard(events=2, arrived=1, missing=1))
    assert main(["release", "scorecard", "6.21.0", "--project", "prod"]) == 0
    assert (
        main(["release", "scorecard", "6.21.0", "--project", "prod", "--fail-on", "missing"]) == 3
    )

    tripl_api.scorecard("prod", _scorecard(events=2, arrived=1, too_early=1, arrived_late=0))
    assert (
        main(["release", "scorecard", "6.21.0", "--project", "prod", "--fail-on", "missing"]) == 0
    )


def test_fail_on_accepts_only_missing(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["release", "scorecard", "6.21.0", "--project", "prod", "--fail-on", "too_early"])
    assert exc.value.code == 2


def test_json_prints_the_document_on_stdout_only(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = _scorecard(events=2, arrived=1, missing=1)
    tripl_api.scorecard("prod", payload)

    assert main(["release", "scorecard", "6.21.0", "--project", "prod", "--json"]) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == payload
    assert "checkout:paid" in captured.err


def test_branch_is_resolved_to_its_id(tripl_api: FakeInstance, configured_env: None) -> None:
    tripl_api.branches("prod", [make_branch("b-77", name="checkout-redesign")])
    route = tripl_api.scorecard("prod", _scorecard())

    assert (
        main(
            ["release", "scorecard", "6.21.0", "--project", "prod", "--branch", "checkout-redesign"]
        )
        == 0
    )
    assert route.calls.last.request.url.params["branch_id"] == "b-77"


def test_a_bare_group_is_a_usage_error(configured_env: None) -> None:
    assert main(["release"]) == 2
