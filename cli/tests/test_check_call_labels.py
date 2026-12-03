"""``tripl check``: a call spec's ``labels`` tells overloads of one callee apart.

``logger.log(category:action:)`` and ``logger.log(eventName:)`` share the
callee ``logger.log``; without ``labels`` the first matching spec took both,
so the second overload read nothing. Fixtures are synthetic.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tripl_cli.check import yamlish
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.scan import scan
from tripl_cli.errors import TriplConfigError


def _repo(root: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


def _config(root: Path, text: str) -> CheckConfig:
    return parse(yamlish.loads(textwrap.dedent(text)), path=None, base=root)


def _routed(
    config: CheckConfig,
) -> list[tuple[int, str | None, str | None, dict[str, object]]]:
    return [
        (item.origin.line, item.event_type, item.name, dict(item.fields))
        for item in scan(config).items
    ]


SWIFT_OVERLOADS = """
    func onAppear() {
        logger.log(category: "settings", action: "open")
        logger.log(eventName: "settings_opened")
    }
"""


def test_a_labelled_spec_takes_its_overload_even_after_a_spec_for_any_call(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"App/Settings.swift": SWIFT_OVERLOADS})
    config = _config(
        root,
        """
        project: demo
        event_types:
          se:
            calls:
              - function: "logger.log"
                args: {category: category, action: action}
          legacy:
            calls:
              - function: "logger.log"
                labels: [eventName]
                args: {eventName: name}
        """,
    )
    assert _routed(config) == [
        (2, "se", None, {"category": "settings", "action": "open"}),
        (3, "legacy", "settings_opened", {}),
    ]


def test_labels_on_both_overloads_route_each_one(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"App/Settings.swift": SWIFT_OVERLOADS})
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy:
            calls:
              - {function: "logger.log", labels: eventName, args: {eventName: name}}
          se:
            calls:
              - function: "logger.log"
                labels: [category, action]
                args: {category: category, action: action}
        """,
    )
    assert _routed(config) == [
        (2, "se", None, {"category": "settings", "action": "open"}),
        (3, "legacy", "settings_opened", {}),
    ]


def test_a_call_missing_a_required_label_falls_through_to_the_next_spec(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Checkout.swift": """
                func pay() {
                    logger.logEvent("pay_tapped", parameters: ["step": "card"])
                    logger.logEvent("pay_shown")
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          with_params:
            calls:
              - function: "logger.logEvent"
                labels: [parameters]
                positional: [name]
                args: {parameters: properties}
          bare:
            calls:
              - {function: "logger.logEvent", positional: [name]}
        """,
    )
    assert _routed(config) == [
        (2, "with_params", "pay_tapped", {}),
        (3, "bare", "pay_shown", {}),
    ]


def test_the_most_labels_win_then_the_first_spec(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Feed.swift": """
                func show() {
                    logger.log(category: "feed", action: "open", label: "top")
                    logger.log(category: "feed", action: "close")
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          short:
            calls:
              - {function: "logger.log", labels: [category], args: {category: category}}
          long:
            calls:
              - function: "logger.log"
                labels: [category, label]
                args: {category: category, label: label}
          other:
            calls:
              - {function: "logger.log", labels: [action], args: {action: action}}
        """,
    )
    assert _routed(config) == [
        (2, "long", None, {"category": "feed", "label": "top"}),
        (3, "short", None, {"category": "feed"}),
    ]


def test_kotlin_named_arguments_are_labels(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Home.kt": """
                fun open() {
                    tracker.log(category = "home", action = "open")
                    tracker.log(eventName = "home_opened")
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
              - {function: "tracker.log", args: {category: category, action: action}}
          legacy:
            calls:
              - {function: "tracker.log", labels: [eventName], args: {eventName: name}}
        """,
    )
    assert _routed(config) == [
        (2, "se", None, {"category": "home", "action": "open"}),
        (3, "legacy", "home_opened", {}),
    ]


def test_objc_selector_specs_take_labels_from_the_selector_parts(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Legacy.m": """
                - (void)viewDidAppear:(BOOL)animated {
                    [self.logger logEventName:@"legacy_opened" parameters:@{}];
                    [self.logger logCategory:@"legacy" action:@"open"];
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
              - objc_selector: "logCategory:action:"
                labels: [logCategory]
                positional: [category, action]
          legacy:
            calls:
              - objc_selector: "logEventName:parameters:"
                labels: [logEventName, parameters]
                positional: [name, properties]
        """,
    )
    assert _routed(config) == [
        (2, "legacy", "legacy_opened", {}),
        (3, "se", None, {"category": "legacy", "action": "open"}),
    ]


def test_without_labels_the_first_spec_still_wins(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"App/Settings.swift": SWIFT_OVERLOADS})
    config = _config(
        root,
        """
        project: demo
        event_types:
          se:
            calls:
              - {function: "logger.log", args: {category: category, action: action}}
          legacy:
            calls:
              - {function: "logger.log", args: {eventName: name}}
        """,
    )
    assert [row[1] for row in _routed(config)] == ["se", "se"]


def test_a_single_label_may_be_given_as_a_bare_string(tmp_path: Path) -> None:
    body = "event_types: {se: {calls: [{function: x, labels: eventName}]}}"
    config = parse(yamlish.loads(body), path=None, base=tmp_path)
    assert config.event_types[0].calls[0].labels == ("eventName",)


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ("{function: x, labels: []}", "labels: name at least one argument label"),
        ("{function: x, labels: }", "labels: name at least one argument label"),
        ("{function: x, labels: [event-name]}", "'event-name' is not an argument label"),
        ("{function: x, labels: ['eventName:']}", "'eventName:' is not an argument label"),
        ("{function: x, labels: [a, a]}", "'a' is listed twice"),
        ("{function: x, labels: [_]}", "'_' is not an argument label"),
        ("{function: x, labels: [eventName, _]}", "'_' is not an argument label"),
        ("{function: x, labels: {a: b}}", "labels: expected a list"),
        (
            "{objc_selector: 'logEvent:parameters:', labels: [eventName]}",
            "'eventName' is not a part of the selector 'logEvent:parameters:'",
        ),
    ],
)
def test_bad_labels_are_config_errors_naming_the_key(
    tmp_path: Path, call: str, message: str
) -> None:
    body = f"event_types: {{se: {{calls: [{call}]}}}}"
    with pytest.raises(TriplConfigError) as excinfo:
        parse(yamlish.loads(body), path=None, base=tmp_path)
    assert "event_types.se.calls[0].labels" in str(excinfo.value)
    assert message in str(excinfo.value)
    assert excinfo.value.exit_code == 2


def test_a_label_in_another_script_is_a_label(tmp_path: Path) -> None:
    """A label the lexer reads as an identifier is one ``labels`` accepts too."""
    root = _repo(
        tmp_path,
        {
            "App/Settings.swift": """
                func onAppear() {
                    logger.log(categoría: "settings", acción: "open")
                    logger.log(eventName: "settings_opened")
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
              - function: "logger.log"
                args: {eventName: name}
          se:
            calls:
              - function: "logger.log"
                labels: [categoría, acción]
                args: {categoría: category, acción: action}
        """,
    )
    assert _routed(config) == [
        (2, "se", None, {"category": "settings", "action": "open"}),
        (3, "legacy", "settings_opened", {}),
    ]
