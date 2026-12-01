"""After an upgrade: a call the newer scan reads, which an older one left dynamic.

The guide's upgrade note (``integrate/tripl-check.md#formats``, and
``run/cli.md``'s "After an upgrade"): a newly read call may report findings on
code nobody changed. A baseline written by the older version does not hold
them, since an entry is keyed by what the call sends, and its entry for that
call (sent with the value unknown) is reported as not seen; writing the
baseline again holds them. The new-findings gate scans both sides with one
version, so it fails only on what the change brings in.

The older reader is this one with the newly read form switched off: Swift's
``a ?? b`` over constants, which was dynamic before it was read as a choice.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import Any

import pytest

from tripl_cli.check import switches
from tripl_cli.cli import main

from .test_check_baseline import BASELINE, repo, validator
from .test_check_gate_cmd import gate

__all__ = ["repo", "validator"]  # the fixtures, used by name

# `Modes.main ?? "checkout"`: the older scan sends `category` unknown (one
# `unknown_event`: no event has the action `pay`); the newer one sends `map`
# (also not an allowed category: two errors) and `checkout` (one error).
UPGRADED = """
    enum Modes {
        static let main = "map"
    }
    func upgraded() {
        Analytics.shared.log(category: Modes.main ?? "checkout", action: "pay", label: "card")
    }
"""


@pytest.fixture
def upgraded(repo: Path) -> Path:
    path = repo / "Sources" / "Upgraded.swift"
    path.write_text(textwrap.dedent(UPGRADED).lstrip("\n"), encoding="utf-8")
    return repo


def _older_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(switches, "fallbacks", lambda span, language: None)


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def _upgraded_findings(document: dict[str, Any]) -> list[tuple[str, str | None, bool]]:
    """``(code, category sent, baselined)`` for each finding on the upgraded call."""
    return sorted(
        (finding["code"], result["fields"].get("category"), finding.get("baselined", False))
        for result in document["results"]
        if result["location"]["path"].endswith("Upgraded.swift")
        for finding in result["findings"]
    )


def test_a_baseline_from_the_older_scan_holds_no_newly_read_finding(
    upgraded: Path,
    validator: Any,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with monkeypatch.context() as older:
        _older_reader(older)
        assert main(["check", "--write-baseline", BASELINE]) == 0
        capsys.readouterr()
        assert main(["check", "--baseline", BASELINE, "--json"]) == 0
        assert _upgraded_findings(_json(capsys)) == [("unknown_event", None, True)]

    # The newer scan, on the same code and the same baseline.
    assert main(["check", "--baseline", BASELINE, "--json"]) == 1
    document = _json(capsys)
    assert _upgraded_findings(document) == [
        ("unknown_event", "checkout", False),
        ("unknown_event", "map", False),
        ("value_not_allowed", "map", False),
    ]
    assert document["baseline"]["stale"] == 1  # the older entry: category unknown
    assert document["summary"]["failing"] == 2  # both values the call may send

    assert main(["check", "--baseline", BASELINE]) == 1
    assert (
        "Baseline: 1 finding it holds was not seen in this run; --prune-baseline drops it."
        in capsys.readouterr().out
    )

    # Written again by the newer scan, the baseline holds them.
    assert main(["check", "--write-baseline", BASELINE]) == 0
    capsys.readouterr()
    assert main(["check", "--baseline", BASELINE, "--json"]) == 0
    document = _json(capsys)
    assert document["baseline"]["stale"] == 0
    assert _upgraded_findings(document) == [
        ("unknown_event", "checkout", True),
        ("unknown_event", "map", True),
        ("value_not_allowed", "map", True),
    ]


def test_the_gate_fails_on_no_newly_read_finding_of_unchanged_code(
    upgraded: Path, validator: Any, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check", "--json"]) == 1
    assert _upgraded_findings(_json(capsys)) == [
        ("unknown_event", "checkout", False),
        ("unknown_event", "map", False),
        ("value_not_allowed", "map", False),
    ]
    clean = (
        'func feed() { Analytics.shared.log(category: "home", action: "open", label: "card") }\n'
    )
    assert gate(upgraded, {"Sources/Clean.swift": clean}) == 0
    out = capsys.readouterr().out
    assert "Upgraded.swift" not in out
    assert "0 call sites fail the run" in out
