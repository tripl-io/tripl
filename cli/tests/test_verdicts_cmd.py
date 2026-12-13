"""``tripl verdicts`` end to end, through ``main([...])`` against a fake instance."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import httpx
import pytest

from tripl_cli.cli import main

from .conftest import API_BASE, FakeInstance

SUMMARY_URL = f"{API_BASE}/projects/prod/signals/verdict-summary"
EXPORT_URL = f"{API_BASE}/projects/prod/signals/verdicts"


def _row(index: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"00000000-0000-0000-0000-{index:012d}",
        "scan_config_id": "scan-1",
        "scope_type": "event",
        "scope_ref": f"evt-{index}",
        "scope_name": f"Event {index}",
        "bucket": f"2026-01-0{index}T00:00:00Z",
        "direction": "spike",
        "actual_value": 480.0,
        "expected_value": 120.0,
        "z_score": 9.0,
        "verdict": "real_issue",
        "expected_reason": None,
        "decided_at": f"2026-01-0{index}T10:00:00Z",
        **extra,
    }


def _summary() -> dict[str, Any]:
    zero = {"expected": 0, "tracking_bug": 0, "false_positive": 0, "real_issue": 0}
    return {
        "since": "2025-12-01T00:00:00Z",
        "until": "2025-12-31T00:00:00Z",
        "days": 30,
        "total": 12,
        "counts": {"expected": 1, "tracking_bug": 0, "false_positive": 3, "real_issue": 8},
        "precision": 8 / 11,
        "scopes": [
            {
                "scan_config_id": "scan-1",
                "scope_type": "event",
                "scope_ref": "evt-1",
                "scope_name": "Landing Viewed",
                "total": 5,
                "counts": {**zero, "false_positive": 3, "real_issue": 2},
                "precision": 0.4,
            },
            {
                "scan_config_id": None,
                "scope_type": "metric",
                "scope_ref": "m-1",
                "scope_name": None,
                "total": 1,
                "counts": {**zero, "expected": 1},
                "precision": None,
            },
        ],
        "scopes_total": 4,
    }


def _stdout_json(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, dict)
    return payload


def test_summary_prints_a_headline_and_a_scope_table(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    route = tripl_api.handler(SUMMARY_URL, lambda _r: httpx.Response(200, json=_summary()))
    assert main(["verdicts", "summary", "--project", "prod", "--days", "30"]) == 0
    out = capsys.readouterr().out
    assert "Last 30 days: 12 verdicts - 8 real, 3 false positive" in out
    assert "precision 73%" in out
    assert "Landing Viewed" in out and "40%" in out
    assert "(unnamed)" in out and "n/a" in out
    assert "2 more scopes not shown." in out
    assert route.calls.last.request.url.params["days"] == "30"


def test_summary_json_is_one_document_on_stdout(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    tripl_api.handler(SUMMARY_URL, lambda _r: httpx.Response(200, json=_summary()))
    assert main(["verdicts", "summary", "--project", "prod", "--json"]) == 0
    document = _stdout_json(capsys)
    assert document["command"] == "verdicts summary" and document["project"] == "prod"
    assert document["total"] == 12 and document["scopes_total"] == 4
    assert document["precision"] == pytest.approx(8 / 11)
    assert len(document["scopes"]) == 2


def test_summary_of_an_empty_project_says_so(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = {**_summary(), "total": 0, "scopes": [], "scopes_total": 0, "precision": None}
    tripl_api.handler(SUMMARY_URL, lambda _r: httpx.Response(200, json=empty))
    assert main(["verdicts", "summary", "--project", "prod"]) == 0
    assert "No verdicts on signals in the last 30 days." in capsys.readouterr().out


def test_summary_needs_exactly_one_project_and_a_sane_window(
    tripl_api: FakeInstance, configured_env: None
) -> None:
    assert main(["verdicts", "summary"]) == 2
    with pytest.raises(SystemExit) as raised:
        main(["verdicts", "summary", "--project", "prod", "--days", "366"])
    assert raised.value.code == 2


def _two_pages(tripl_api: FakeInstance) -> httpx.Request | None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") is None:
            return httpx.Response(
                200, json={"items": [_row(1), _row(2)], "total": 3, "next_cursor": "c2"}
            )
        assert request.url.params["cursor"] == "c2"
        return httpx.Response(
            200,
            json={
                "items": [_row(3, scope_name=None, actual_value=None, expected_value=None)],
                "total": 3,
                "next_cursor": None,
            },
        )

    tripl_api.handler(EXPORT_URL, respond)
    return None


def test_export_walks_every_page_and_writes_csv(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_pages(tripl_api)
    code = main(
        [
            "verdicts",
            "export",
            "--project",
            "prod",
            "--verdict",
            "real_issue",
            "--from",
            "2026-01-01T00:00:00Z",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    rows = list(csv.reader(io.StringIO(captured.out)))
    assert rows[0][:3] == ["id", "scan_config_id", "scope_type"]
    assert len(rows) == 4
    assert rows[3][4] == "" and rows[3][7] == ""  # a gone anomaly row: empty cells
    assert "exported 3 of 3 labelled signals." in captured.err
    calls = tripl_api.router.calls
    first = calls[0].request.url.params
    assert first["verdict"] == "real_issue" and first["from"] == "2026-01-01T00:00:00Z"
    assert first["limit"] == "200"


def test_export_csv_neutralises_formula_cells_but_json_stays_raw(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    page = {
        "items": [_row(1, scope_name="=1+1", actual_value=-5.0)],
        "total": 1,
        "next_cursor": None,
    }
    tripl_api.handler(EXPORT_URL, lambda request: httpx.Response(200, json=page))
    assert main(["verdicts", "export", "--project", "prod"]) == 0
    rows = list(csv.reader(io.StringIO(capsys.readouterr().out)))
    header = rows[0]
    assert rows[1][header.index("scope_name")] == "'=1+1"
    assert rows[1][header.index("actual_value")] == "-5.0"
    assert main(["verdicts", "export", "--project", "prod", "--json"]) == 0
    assert _stdout_json(capsys)["items"][0]["scope_name"] == "=1+1"


def test_export_json_is_one_envelope(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_pages(tripl_api)
    assert main(["verdicts", "export", "--project", "prod", "--format", "json"]) == 0
    document = _stdout_json(capsys)
    assert document["command"] == "verdicts export"
    assert (document["total"], document["truncated"], len(document["items"])) == (3, False, 3)


def test_export_cut_short_by_max_rows_says_so_and_exits_1(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_pages(tripl_api)
    code = main(["verdicts", "export", "--project", "prod", "--max-rows", "2", "--json"])
    assert code == 1
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["truncated"] is True and len(document["items"]) == 2
    assert "INCOMPLETE" in captured.err and "--max-rows 2" in captured.err


def test_max_rows_also_cuts_a_last_page_that_overshoots(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """One page holds everything and has no next cursor: the cap still applies."""
    page = {"items": [_row(1), _row(2), _row(3)], "total": 3, "next_cursor": None}
    tripl_api.handler(EXPORT_URL, lambda request: httpx.Response(200, json=page))
    code = main(["verdicts", "export", "--project", "prod", "--max-rows", "2", "--json"])
    assert code == 1
    document = json.loads(capsys.readouterr().out)
    assert document["truncated"] is True and len(document["items"]) == 2
    # Exactly the cap and nothing after it is a complete export.
    assert main(["verdicts", "export", "--project", "prod", "--max-rows", "3", "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["truncated"] is False and len(document["items"]) == 3


def test_export_refuses_an_inverted_window(tripl_api: FakeInstance, configured_env: None) -> None:
    code = main(
        [
            "verdicts",
            "export",
            "--project",
            "prod",
            "--from",
            "2026-02-01T00:00:00Z",
            "--to",
            "2026-01-01T00:00:00Z",
        ]
    )
    assert code == 2
    assert not tripl_api.router.calls
