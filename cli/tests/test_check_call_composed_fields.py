"""``tripl check``: a call spec's ``compose`` builds one field from several arguments.

A screen-view wrapper may send page ``"<screen>/<id>"`` built from its
``screen:`` and ``id:`` arguments; mapping one argument to one field cannot say
that. ``compose: {page: "{screen}/{id}"}`` can. Fixtures are synthetic.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from tripl_cli.check import yamlish
from tripl_cli.check.compose import Placeholder, composed, parse_template
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.inventory import inventory
from tripl_cli.check.listing import render_listing
from tripl_cli.check.model import REASON_CONCATENATION, REASON_PARAMETER
from tripl_cli.check.scan import scan
from tripl_cli.check.values import Value, dynamic, text
from tripl_cli.cli import main
from tripl_cli.errors import TriplConfigError


def _repo(root: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


def _config(root: Path, text: str) -> CheckConfig:
    return parse(yamlish.loads(textwrap.dedent(text)), path=None, base=root)


def _sent(config: CheckConfig) -> list[tuple[int, str | None, dict[str, object]]]:
    return sorted(
        ((item.origin.line, item.name, dict(item.fields)) for item in scan(config).items),
        key=repr,
    )


SCREEN_CONFIG = """
    project: demo
    event_types:
      pv:
        calls:
          - function: "trackScreen"
            args: {screen: screen}
            compose: {page: "{screen}/{id}"}
"""


def test_a_field_is_built_from_the_labelled_arguments_it_names(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Screens.swift": """
                func show(offerId: String, flag: Bool) {
                    trackScreen(screen: "home", id: "main")
                    trackScreen(screen: "paywall", id: offerId)
                    trackScreen(screen: "home")
                    trackScreen(screen: flag ? "a" : "b", id: "x")
                    trackScreen(screen: "promo", id: "\\(offerId)")
                }
            """
        },
    )
    items = scan(_config(root, SCREEN_CONFIG)).items
    assert [(item.origin.line, dict(item.fields)) for item in items] == [
        (2, {"screen": "home", "page": "home/main"}),
        # A dynamic part makes the whole field dynamic.
        (3, {"screen": "paywall", "page": None}),
        # An argument it names is not passed: no field, as for an `args` one.
        (4, {"screen": "home"}),
        # `screen` is one argument: its field and the page take the same branch.
        (5, {"screen": "a", "page": "a/x"}),
        (5, {"screen": "b", "page": "b/x"}),
        # An interpolated part keeps its hole, as the same text in the code would.
        (6, {"screen": "promo", "page": "promo/${offerId}"}),
    ]
    assert items[1].dynamic == ("page",)


def test_compose_reads_kotlin_named_and_positional_arguments(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Screens.kt": """
                fun show() {
                    trackScreen("home", id = "main")
                    trackScreen(screen = "cart", id = "edit")
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            calls:
              - function: "trackScreen"
                args: {screen: null, id: null}
                compose: {page: "{0}{screen}/{id}"}
        """,
    )
    # `{0}` is the first unlabelled argument, `{screen}` the labelled one:
    # each call passes one of the two, so the field is sent by neither.
    assert _sent(config) == [(2, None, {}), (3, None, {})]
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            calls:
              - {function: "trackScreen", labels: [screen], compose: {page: "{screen}/{id}"}}
              - {function: "trackScreen", compose: {page: "{0}/{id}"}}
        """,
    )
    assert _sent(config) == [
        (2, None, {"id": "main", "page": "home/main"}),
        (3, None, {"screen": "cart", "id": "edit", "page": "cart/edit"}),
    ]


def test_compose_reads_java_positions_objc_selector_parts_and_ts_object_keys(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Screens.java": """
                class Screens {
                    void show() {
                        Tracker.screen("home", "main");
                    }
                }
            """,
            "App/Screens.m": """
                - (void)show {
                    [Tracker trackScreen:@"home" id:@"main"];
                }
            """,
            "web/screens.ts": """
                function show() {
                    trackScreen({ screen: "home", ids: { id: "main" } });
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            calls:
              - function: "Tracker.screen"
                positional: [screen, null]
                compose: {page: "{0}/{1}"}
              - objc_selector: "trackScreen:id:"
                positional: [screen, null]
                compose: {page: "{trackScreen}/{1}"}
              - function: "trackScreen"
                object_arg: 0
                args: {screen: screen}
                compose: {page: "{screen}/{ids.id}"}
        """,
    )
    assert _sent(config) == [
        (2, None, {"screen": "home", "page": "home/main"}),
        (2, None, {"screen": "home", "page": "home/main"}),
        (3, None, {"screen": "home", "page": "home/main"}),
    ]


def test_compose_builds_a_name_and_reads_braces_written_twice(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {"App/Flows.swift": 'func f() {\n    logStep(flow: "signup", step: "email")\n}\n'},
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy:
            calls:
              - function: "logStep"
                args: {flow: null, step: null}
                compose: {name: "{flow}_{step}", variant: "{{{step}}}"}
        """,
    )
    [item] = scan(config).items
    assert (item.name, dict(item.fields)) == ("signup_email", {"variant": "{email}"})


def test_an_argument_in_a_template_and_its_own_field_takes_one_branch_in_both(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Flows.swift": """
                func f(c: Bool, d: Bool) {
                    track(flow: c ? "signup" : "login", step: "start")
                    track(flow: c ? "signup" : "login", step: d ? "a" : "b", mode: "x")
                }
            """,
            "web/flows.ts": """
                function f(c: boolean) {
                    track({ flow: c ? "signup" : "login", step: "start" });
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy:
            calls:
              - function: "track"
                languages: [swift]
                args: {flow: flow, step: null, mode: mode}
                compose: {name: "{flow}_{step}", page: "{flow}/{mode}"}
              - function: "track"
                languages: [typescript]
                object_arg: 0
                args: {flow: flow}
                compose: {name: "{flow}_{step}"}
        """,
    )
    assert _sent(config) == sorted(
        [
            # Never `signup_start` with flow `login`: the call cannot send it.
            (2, "signup_start", {"flow": "signup"}),
            (2, "login_start", {"flow": "login"}),
            # `step` is a branch of its own: it pairs with either flow.
            (3, "signup_a", {"flow": "signup", "mode": "x", "page": "signup/x"}),
            (3, "signup_b", {"flow": "signup", "mode": "x", "page": "signup/x"}),
            (3, "login_a", {"flow": "login", "mode": "x", "page": "login/x"}),
            (3, "login_b", {"flow": "login", "mode": "x", "page": "login/x"}),
            (2, "signup_start", {"flow": "signup"}),
            (2, "login_start", {"flow": "login"}),
        ],
        key=repr,
    )


def test_a_template_reads_an_implicit_member_as_its_own_field_does(tmp_path: Path) -> None:
    # `screen` goes to `section`: the field and the template must resolve
    # `.paywall` through one enum, or the linked branches come apart.
    root = _repo(
        tmp_path,
        {
            "App/Screens.swift": """
                enum Screen: String { case paywall = "s_pay"; case home = "s_home" }
                enum Section: String { case paywall = "sec_pay"; case home = "sec_home" }
                func f(c: Bool) {
                    trackScreen(screen: c ? .paywall : .home, id: "x")
                    trackScreen(screen: .paywall, id: "x")
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            calls:
              - function: "trackScreen"
                args: {screen: section, id: null}
                compose: {page: "{screen}/{id}"}
        """,
    )
    assert _sent(config) == sorted(
        [
            (4, None, {"section": "sec_pay", "page": "sec_pay/x"}),
            (4, None, {"section": "sec_home", "page": "sec_home/x"}),
            (5, None, {"section": "sec_pay", "page": "sec_pay/x"}),
        ],
        key=repr,
    )


def test_a_template_missing_an_argument_sends_no_field_even_from_a_default_label(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Screens.swift": """
                func show() {
                    trackScreen(page: "legacy", screen: "a")
                    trackScreen(page: "legacy", screen: "a", id: "1")
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            calls:
              - {function: "trackScreen", compose: {page: "{screen}/{id}"}}
        """,
    )
    # The helper builds `page` itself: its `page:` argument is not the field.
    assert _sent(config) == [
        (2, None, {"screen": "a"}),
        (3, None, {"screen": "a", "id": "1", "page": "a/1"}),
    ]


def test_compose_goes_through_the_field_map(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {"App/Screens.swift": 'func f() {\n    trackScreen(screen: "home", id: "main")\n}\n'},
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            field_map: {page: url}
            calls:
              - function: "trackScreen"
                args: {screen: null, id: null}
                compose: {page: "{screen}/{id}"}
        """,
    )
    assert _sent(config) == [(2, None, {"url": "home/main"})]


def test_composed_values_keep_the_part_reason_and_cap_the_choices() -> None:
    template = parse_template("{a}/{b}", "compose.page")
    a, b = Placeholder(label="a"), Placeholder(label="b")
    unread = dynamic(reason=REASON_PARAMETER, expression="b", path=("b",))
    assert composed(template, {a: text("x"), b: unread}) is unread
    assert composed(template, {a: text("x")}) is None
    assert composed(template, {a: text("x"), b: Value("absent")}) is None
    entries = Value("entries", entries=(("k", text("v")),))
    assert composed(template, {a: text("x"), b: entries}) == dynamic(
        reason=REASON_CONCATENATION, expression="{a}/{b}"
    )
    many = Value("choices", choices=tuple(str(n) for n in range(10)))
    built = composed(template, {a: many, b: many})
    assert built is not None
    assert (built.kind, built.reason) == ("dynamic", REASON_CONCATENATION)
    # One placeholder named twice takes one value in both places.
    twice = parse_template("{a}-{a}", "compose.page")
    assert composed(twice, {a: Value("choices", choices=("x", "y"))}) == Value(
        "choices", choices=("x-x", "y-y")
    )


# --- config errors ---------------------------------------------------------------
@pytest.mark.parametrize(
    ("call", "message"),
    [
        ('{function: "f", compose: {page: "{screen} {id"}}', "has a lone '{'"),
        ('{function: "f", compose: {page: "a}"}}', "has a lone '}'"),
        ('{function: "f", compose: {page: "{}/{id}"}}', "{} in '{}/{id}' is not an argument label"),
        ('{function: "f", compose: {page: "{a b}"}}', "is not an argument label or position"),
        ('{function: "f", compose: {page: "home"}}', "names no argument; a constant value"),
        ('{function: "f", compose: {page: "{{x}}"}}', "names no argument"),
        ('{function: "f", compose: {page: 1}}', "expected a template string"),
        ('{function: "f", compose: {properties: "{a}"}}', "is not one it can build"),
        ('{function: "f", compose: {"value:number": "{a}"}}', "is not one it can build"),
        ('{function: "f", compose: {"name:iglu": "{a}"}}', "is not one it can build"),
        ('{function: "f", compose: {page: "{user.id}"}}', "names a nested key"),
        (
            '{objc_selector: "trackScreen:id:", compose: {page: "{screen}/{id}"}}',
            "{screen} in '{screen}/{id}' is not a part of the selector",
        ),
        (
            '{objc_selector: "trackScreen:id:", compose: {page: "{2}"}}',
            "is past the selector 'trackScreen:id:', which takes 2 argument(s)",
        ),
        (
            '{function: "f", args: {page: page}, compose: {page: "{a}/{b}"}}',
            "'page' is also mapped from an argument (to 'page'); a field comes from "
            "`compose` or from an argument",
        ),
        (
            '{function: "f", positional: ["field:page"], compose: {page: "{a}"}}',
            "also mapped from an argument",
        ),
        (
            '{function: "f", set: {page: home}, compose: {page: "{a}"}}',
            "'page' is also given by `set` (page: 'home'); give it one value or build it",
        ),
        (
            '{function: "f", args: {schema: "name:iglu"}, compose: {name: "{a}"}}',
            "'name' is also mapped from an argument (to 'name:iglu')",
        ),
    ],
)
def test_a_bad_compose_is_a_config_error(tmp_path: Path, call: str, message: str) -> None:
    with pytest.raises(TriplConfigError) as raised:
        _config(tmp_path, f"project: demo\nevent_types:\n  pv:\n    calls:\n      - {call}\n")
    assert message in str(raised.value)
    assert "event_types.pv.calls[0]" in str(raised.value)


@pytest.mark.parametrize("name", ["\u00b2", "\u2460"])
def test_a_digit_that_is_no_number_is_a_label_not_a_crash(tmp_path: Path, name: str) -> None:
    """``{²}`` passes as a label (``\\w`` but not ``\\d``); ``int('²')`` would raise."""
    config = _config(
        tmp_path,
        "project: demo\nevent_types:\n  pv:\n    calls:\n"
        f'      - {{function: "f", compose: {{page: "{{{name}}}/x"}}}}\n',
    )
    assert config is not None


def test_an_argument_a_template_reads_may_also_go_to_its_own_field(tmp_path: Path) -> None:
    config = _config(tmp_path, SCREEN_CONFIG)
    [spec] = config.event_types[0].calls
    assert spec.args == {"screen": "screen"}
    assert str(spec.composed["page"].placeholders[1]) == "id"


# --- --list --------------------------------------------------------------------
def test_list_marks_a_built_value_and_counts_its_arguments_as_mapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(
        tmp_path,
        {
            ".tripl/check.yml": SCREEN_CONFIG,
            "App/Screens.swift": """
                func show(offerId: String) {
                    trackScreen(screen: "home", id: "main")
                    trackScreen(screen: "paywall", id: offerId, extra: 1)
                }
            """,
        },
    )
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    config = _config(root, SCREEN_CONFIG)
    listing = render_listing(inventory(config), config=None)
    assert "trackScreen  screen=home page=home/main (compose)\n" in listing
    # `id` is read by the template, so only `extra` is an argument mapped nowhere.
    assert (
        "trackScreen  screen=paywall page=? (compose)\n"
        "    page: parameter offerId of show (line 1)\n"
        "    not mapped: extra\n"
    ) in listing
    assert "show  App/Screens.swift:1  forwards offerId (#0) to page" in listing
    assert main(["check", "--list", "--json"]) == 0
    read, unread = json.loads(capsys.readouterr().out)["calls"]
    assert read["read"]["from_spec"] == {"page": "compose"}
    assert (read["read"]["unmapped"], unread["read"]["unmapped"]) == ([], ["extra"])
    assert read["read"]["fields"]["page"]["text"] == "home/main"
    assert unread["dynamic"] == {"page": "parameter"}
    assert unread["read"]["fields"]["page"]["declared"] == {
        "function": "show",
        "line": 1,
        "type": None,
    }


def test_list_gives_no_label_advice_for_a_field_compose_or_set_gives(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Screens.swift": """
                func show() {
                    trackScreen(screen: "home", id: "1", kind: "full")
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          pv:
            calls:
              - function: "trackScreen"
                compose: {screen: "{screen}/{id}"}
                set: {kind: page}
        """,
    )
    [call] = inventory(config).calls
    assert dict(call.read.from_spec) == {"screen": "compose", "kind": "set"}
    # `screen` and `kind` came from the spec; only `id` is read from its label.
    assert call.default_label_fields == (("id", "id"),)


def test_two_compose_keys_the_field_map_leads_to_one_field_are_a_config_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(TriplConfigError) as raised:
        _config(
            tmp_path,
            """
            project: demo
            event_types:
              pv:
                field_map: {screen_page: page}
                calls:
                  - function: "f"
                    compose: {page: "{a}/{b}", screen_page: "{b}"}
            """,
        )
    assert "pv.calls[0].compose.screen_page: 'screen_page' and 'page' are one field ('page'" in (
        str(raised.value)
    )


def test_a_swift_shorthand_call_with_arguments_is_not_a_same_named_function(
    tmp_path: Path,
) -> None:
    # `.purchase(id: nil)` is a case with an associated value (or a static
    # method of the parameter's type); a `purchase()` on another type that
    # returns a string says nothing about it.
    root = _repo(
        tmp_path,
        {
            "App/Names.swift": """
                class Names {
                    class func purchase() -> String {
                        return "mobile_purchase"
                    }
                }
                enum Screen {
                    case purchase(id: String?)
                }
            """,
            "App/View.swift": """
                func show() {
                    trackScreen(screen: .purchase(id: nil), id: "about_trial")
                    trackScreen(screen: .purchase(), id: "about_trial")
                }
            """,
        },
    )
    assert _sent(_config(root, SCREEN_CONFIG)) == [
        (2, None, {"screen": None, "page": None}),
        # No arguments: only a function can be called so, and the one there is reads.
        (3, None, {"screen": "mobile_purchase", "page": "mobile_purchase/about_trial"}),
    ]
