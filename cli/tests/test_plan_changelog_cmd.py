"""``tripl plan changelog REVISION --compare-to ID``."""

from __future__ import annotations

import json

import pytest

from tripl_cli.cli import main

from .conftest import FakeInstance

NEW = "2d1b8a3e-6f47-4c0a-9a53-0c8f7d5e1b11"
OLD = "9e4c2f10-3b7a-4d68-8f21-5a6b7c8d9e00"
MARKDOWN = "# Plan changes\n\n1 added\n\n## Added\n\n### Events\n\n- **signup** (in auth)\n"


def _payload() -> dict[str, object]:
    return {
        "revision_id": NEW,
        "compare_to": OLD,
        "summary": {"renamed": 0, "deprecated": 0, "removed": 0, "added": 1, "changed": 0},
        "housekeeping_count": 0,
        "items": [{"entity_type": "event", "kind": "added", "name": "signup", "parent": "auth"}],
        "markdown": MARKDOWN,
    }


def test_prints_the_markdown_exactly_as_served(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    route = tripl_api.changelog("prod", NEW, _payload())

    assert main(["plan", "changelog", NEW, "--compare-to", OLD, "--project", "prod"]) == 0

    assert capsys.readouterr().out == MARKDOWN
    assert route.calls.last.request.url.params["compare_to"] == OLD


def test_json_prints_the_whole_payload_and_nothing_else(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    tripl_api.changelog("prod", NEW, _payload())

    assert main(["plan", "changelog", NEW, "--compare-to", OLD, "--project", "prod", "--json"]) == 0

    assert json.loads(capsys.readouterr().out) == _payload()


def test_compare_to_is_required(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["plan", "changelog", NEW, "--project", "prod"])
    assert exit_info.value.code == 2
    assert "--compare-to" in capsys.readouterr().err


def test_a_malformed_revision_id_is_a_usage_error(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["plan", "changelog", "latest", "--compare-to", OLD, "--project", "prod"])
    assert exit_info.value.code == 2
    assert "not a revision ID" in capsys.readouterr().err


def test_an_unknown_revision_fails_with_the_server_message(
    tripl_api: FakeInstance, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    tripl_api.changelog("prod", NEW, {"detail": "Plan revision not found"}, status=404)

    code = main(["plan", "changelog", NEW, "--compare-to", OLD, "--project", "prod"])

    assert code == 1
    assert "not found" in capsys.readouterr().err.lower()
