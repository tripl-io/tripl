"""``tripl check``: a call spec's ``set`` gives a field the value its helper fixes.

A feature helper such as ``logAuthEvent(action:label:)`` always sends category
``auth`` from its own body; its calls pass only the other fields. ``set`` puts
that value on every matched call, read as if the call had passed it as a
literal. Fixtures are synthetic.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import Any

import pytest

from tripl_cli.check import yamlish
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.inventory import inventory
from tripl_cli.check.listing import render_listing
from tripl_cli.check.scan import scan
from tripl_cli.cli import main
from tripl_cli.errors import TriplConfigError

from .conftest import FakeInstance
from .test_check_cmd import VALIDATE_URL, _respond


def _repo(root: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


def _config(root: Path, text: str) -> CheckConfig:
    return parse(yamlish.loads(textwrap.dedent(text)), path=None, base=root)


def _sent(config: CheckConfig) -> list[tuple[int, str | None, dict[str, object]]]:
    return [(item.origin.line, item.name, dict(item.fields)) for item in scan(config).items]


AUTH_CONFIG = """
    project: demo
    event_types:
      se:
        calls:
          - function: "logAuthEvent"
            args: {action: action, label: label}
            set: {category: auth}
"""


@pytest.mark.parametrize(
    ("path", "source"),
    [
        (
            "App/Login.swift",
            """
            func onLogin() {
                logAuthEvent(action: "login", label: "email")
            }
            """,
        ),
        (
            "app/Login.kt",
            """
            fun onLogin() {
                logAuthEvent(action = "login", label = "email")
            }
            """,
        ),
        (
            "web/login.ts",
            """
            function onLogin() {
                logAuthEvent({ action: "login", label: "email" });
            }
            """,
        ),
    ],
)
def test_a_set_field_is_sent_with_the_fields_the_call_passes(
    tmp_path: Path, path: str, source: str
) -> None:
    root = _repo(tmp_path, {path: source})
    text = AUTH_CONFIG
    if path.endswith(".ts"):
        text = text.replace("args: {action", "object_arg: 0\n            args: {action")
    assert _sent(_config(root, text)) == [
        (2, None, {"action": "login", "label": "email", "category": "auth"}),
    ]


def test_set_reaches_objc_selectors_and_java_positions(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Login.m": """
                - (void)onLogin {
                    [Tracker logAuthAction:@"login" label:@"email"];
                }
            """,
            "app/Login.java": """
                class Login {
                    void onLogin() {
                        Tracker.logAuthEvent("login", "email");
                    }
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          se:
            calls:
              - objc_selector: "logAuthAction:label:"
                positional: [action, label]
                set: {category: auth}
              - function: "Tracker.logAuthEvent"
                positional: [action, label]
                set: {category: auth}
        """,
    )
    assert sorted(_sent(config), key=repr) == [
        (2, None, {"action": "login", "label": "email", "category": "auth"}),
        (3, None, {"action": "login", "label": "email", "category": "auth"}),
    ]


def test_set_gives_a_name_to_a_helper_for_one_flat_event(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Paywall.swift": """
                func show() {
                    logPaywallShown(properties: ["source": "onboarding"])
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy:
            calls:
              - function: "logPaywallShown"
                set: {name: paywall_shown, "field:name": paywall}
        """,
    )
    [item] = scan(config).items
    assert (item.name, dict(item.fields)) == ("paywall_shown", {"name": "paywall"})
    assert item.properties == {"source": "onboarding"}


def test_set_makes_a_call_with_no_other_value_read_sendable(tmp_path: Path) -> None:
    """A call that passes only dynamic values is still sent: the set field is known."""
    root = _repo(
        tmp_path,
        {
            "App/Login.swift": """
                func onLogin(method: String) {
                    logAuthEvent(action: method, label: method)
                }
            """
        },
    )
    [item] = scan(_config(root, AUTH_CONFIG)).items
    assert item.sendable
    assert dict(item.fields) == {"action": None, "label": None, "category": "auth"}
    assert item.dynamic == ("action", "label")


def test_set_wins_over_a_label_the_default_mapping_leads_to_the_field(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Login.swift": """
                func onLogin() {
                    logAuthEvent(category: "legacy", action: "login")
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          se:
            calls:
              - {function: "logAuthEvent", set: {category: auth}}
        """,
    )
    assert _sent(config) == [(2, None, {"category": "auth", "action": "login"})]


def test_set_goes_through_the_field_map(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {"App/Login.swift": 'func f() {\n    logAuthEvent(action: "login")\n}\n'},
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          se:
            field_map: {category: event_category}
            calls:
              - {function: "logAuthEvent", args: {action: action}, set: {category: auth}}
        """,
    )
    assert _sent(config) == [(2, None, {"action": "login", "event_category": "auth"})]


# --- config errors ---------------------------------------------------------------
@pytest.mark.parametrize(
    ("call", "message"),
    [
        (
            '{function: "f", args: {kind: category}, set: {category: auth}}',
            "'category' is also mapped from an argument (to 'category')",
        ),
        (
            '{function: "f", positional: [action, category], set: {category: auth}}',
            "also mapped from an argument",
        ),
        (
            '{function: "f", chain: {category: category}, set: {category: auth}}',
            "also mapped from an argument",
        ),
        (
            '{function: "f", args: {kind: "field:category"}, set: {category: auth}}',
            "also mapped from an argument",
        ),
        ('{function: "f", name_arg: 0, set: {name: x}}', "also mapped from an argument"),
        (
            '{function: "f", args: {schema: "name:iglu"}, set: {name: x}}',
            "'name' is also mapped from an argument (to 'name:iglu')",
        ),
        (
            '{function: "f", set: {category: a, "field:category": b}}',
            "'field:category' and 'category' are one field ('category'",
        ),
        ('{function: "f", set: {properties: x}}', "is not one it can set"),
        ('{function: "f", set: {"value:number": "1"}}', "is not one it can set"),
        ('{function: "f", set: {category: 1}}', 'expected a string, got int 1; quote it, e.g. "1"'),
        ('{function: "f", set: {category: [a]}}', "expected a string, got list"),
        ('{function: "f", set: [category]}', ".set: expected a mapping"),
        ('{function: "f", set: {"bad:target": x}}', "is not a target"),
    ],
)
def test_a_bad_set_is_a_config_error(tmp_path: Path, call: str, message: str) -> None:
    with pytest.raises(TriplConfigError, match=None) as raised:
        _config(tmp_path, f"project: demo\nevent_types:\n  se:\n    calls:\n      - {call}\n")
    assert message in str(raised.value)
    assert "event_types.se.calls[0].set" in str(raised.value)


def test_a_field_map_leading_a_mapped_target_to_a_set_field_is_a_config_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(TriplConfigError, match="also mapped from an argument"):
        _config(
            tmp_path,
            """
            project: demo
            event_types:
              se:
                field_map: {kind: category}
                calls:
                  - {function: "f", args: {kind: kind}, set: {category: auth}}
            """,
        )


def test_two_set_keys_the_field_map_leads_to_one_field_are_a_config_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(TriplConfigError) as raised:
        _config(
            tmp_path,
            """
            project: demo
            event_types:
              se:
                field_map: {cat: category}
                calls:
                  - {function: "f", args: {action: action}, set: {category: auth, cat: other}}
            """,
        )
    assert "se.calls[0].set.cat: 'cat' and 'category' are one field ('category'" in str(
        raised.value
    )


def test_set_and_an_argument_mapped_to_null_live_together(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        """
        project: demo
        event_types:
          se:
            calls:
              - {function: "f", args: {category: null, action: action}, set: {category: auth}}
        """,
    )
    assert dict(config.event_types[0].calls[0].fixed) == {"category": "auth"}


# --- --list --------------------------------------------------------------------
def test_list_marks_a_set_value_in_the_text_and_the_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(
        tmp_path,
        {
            ".tripl/check.yml": AUTH_CONFIG,
            "App/Login.swift": """
                func onLogin() {
                    logAuthEvent(action: "login", label: "email")
                }
            """,
        },
    )
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    config = _config(root, AUTH_CONFIG)
    text = render_listing(inventory(config), config=None)
    assert "logAuthEvent  action=login label=email category=auth (set)\n" in text
    assert main(["check", "--list", "--json"]) == 0
    [call] = json.loads(capsys.readouterr().out)["calls"]
    assert call["read"]["from_spec"] == {"category": "set"}
    assert call["read"]["fields"]["category"]["kind"] == "text"
    assert call["items"][0]["fields"] == {"action": "login", "label": "email", "category": "auth"}


# --- validated like a literal argument -----------------------------------------------
@pytest.fixture
def validator(tripl_api: FakeInstance) -> Any:
    return tripl_api.handler(VALIDATE_URL, _respond, method="POST")


@pytest.mark.parametrize(
    ("category", "exit_code", "codes"),
    # A category the plan does not allow, set or passed, names no event either.
    [("checkout", 0, []), ("billing", 1, ["unknown_event", "value_not_allowed"])],
)
def test_a_set_value_is_checked_against_the_plan_like_a_literal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    validator: Any,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    category: str,
    exit_code: int,
    codes: list[str],
) -> None:
    root = _repo(
        tmp_path,
        {
            ".tripl/check.yml": AUTH_CONFIG.replace("auth", category),
            "App/Pay.swift": """
                func pay() {
                    logAuthEvent(action: "submit", label: "card")
                }
            """,
        },
    )
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    assert main(["check", "--format", "json"]) == exit_code
    [request] = [call.request for call in validator.calls]
    [sent] = json.loads(request.content)["items"]
    assert sent["fields"] == {"action": "submit", "label": "card", "category": category}
    document = json.loads(capsys.readouterr().out)
    [result] = document["results"]
    assert [finding["code"] for finding in result["findings"]] == codes
