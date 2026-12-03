"""``tripl check`` static mode: tokenizer, call finder, enum index, presets.

Every fixture here is SYNTHETIC — made-up wrappers (``Analytics.shared``),
made-up enums (``AppEvents.Category``) — written to exercise the call SHAPES
real apps use: multi-line labelled wrapper calls, enum shorthand resolved from
another file, the Objective-C selector form, interpolated legacy names, names
returned by a function, and the Segment/Amplitude/Snowplow SDK calls in
TypeScript and Kotlin.

The last sections cover what ``tripl check --list`` adds on top of the same
scan: why a value was not read, the function scopes that refine a variable
into a parameter or a local, the forwarders, and the unmatched calls that look
like tracking.
"""

from __future__ import annotations

import inspect
import sys
import textwrap
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import Any, SupportsIndex, overload

import pytest

from tripl_cli.check import inventory as inventory_module
from tripl_cli.check import yamlish
from tripl_cli.check.calls import Arg, closers, find_calls, matching
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.inventory import (
    ForwardedParameter,
    Inventory,
    ListedCall,
    Location,
    inventory,
    summarize,
)
from tripl_cli.check.lexer import STRING, Interp, Token, tokenize
from tripl_cli.check.listing import render_listing
from tripl_cli.check.model import REASON_CODES, CheckItem
from tripl_cli.check.scan import Snapshot, base_items, glob_regex, scan
from tripl_cli.check.scopes import FunctionScope, ScopeIndex
from tripl_cli.check.symbols import SymbolIndex, template_text, variable_name
from tripl_cli.check.values import EXPRESSION_MAX, Evaluator, Value
from tripl_cli.errors import TriplConfigError


def _repo(root: Path, files: dict[str, str]) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


def _config(root: Path, text: str) -> CheckConfig:
    return parse(yamlish.loads(textwrap.dedent(text)), path=None, base=root)


def _summary(items: tuple[CheckItem, ...]) -> list[dict[str, Any]]:
    return [
        {
            "at": f"{item.origin.path}:{item.origin.line}",
            "type": item.event_type,
            "name": item.name,
            "fields": dict(item.fields),
            "properties": None if item.properties is None else dict(item.properties),
        }
        for item in items
    ]


# --- tokenizer -------------------------------------------------------------------
def test_swift_interpolation_keeps_parentheses_inside_strings_inside_it() -> None:
    [token] = [t for t in tokenize('let x = "a\\(f(")"))b"', "swift") if t.kind == STRING]
    assert token.parts == ("a", Interp('f(")")'), "b")


def test_kotlin_templates_become_plan_variable_tokens() -> None:
    source = 'val n = "promo_${sheet.id}_$kind"'
    [token] = [t for t in tokenize(source, "kotlin") if t.kind == STRING]
    assert token.parts == ("promo_", Interp("sheet.id"), "_", Interp("kind"))
    assert template_text(token.parts) == "promo_${id}_${kind}"


def test_typescript_template_literals_nest() -> None:
    [token] = [t for t in tokenize("f(`a${`b${c}`}d`)", "ts") if t.kind == STRING]
    assert token.parts[0] == "a" and token.parts[-1] == "d"
    assert isinstance(token.parts[1], Interp)


def test_objc_at_strings_and_escapes() -> None:
    [token] = [t for t in tokenize('x = @"say \\"hi\\"";', "objc") if t.kind == STRING]
    assert token.at is True
    assert token.parts == ('say "hi"',)


def test_comments_and_regex_literals_hide_no_calls_and_break_no_parens() -> None:
    source = textwrap.dedent(
        """
        // analytics.track("Commented Out")
        /* analytics.track("Also Commented") */
        const re = /\\)/g;
        analytics.track("Real", { a: 1 });
        """
    )
    found = find_calls(tokenize(source, "ts"), "ts", source)
    calls = [call for call in found if call.callee == "analytics.track"]
    assert len(calls) == 1
    assert calls[0].args[0].tokens[0].parts == ("Real",)


@pytest.mark.parametrize(
    ("expr", "name"),
    [
        ("id", "id"),
        ("sheet.id", "id"),
        ("type.rawValue", "type"),
        ("kind.value", "kind"),
        # Only rawValue / value are accessors; any other member IS the variable.
        ("sheet.title", "title"),
        ("item.name", "name"),
        ("self.id", "id"),
        ("name(for: x)", "name"),
        ("", "value"),
    ],
)
def test_variable_names_for_interpolations(expr: str, name: str) -> None:
    assert variable_name(expr) == name


def _callees(source: str, language: str) -> list[str]:
    source = textwrap.dedent(source)
    return [call.callee for call in find_calls(tokenize(source, language), language, source)]


@pytest.mark.parametrize(
    ("language", "source", "callees"),
    [
        ("ts", "if (a) track(1); while (a) y(); for (;;) q(); return (b);", ["track", "y", "q"]),
        ("ts", "switch (k) { case 1: track(2) } throw (e); typeof (a);", ["track"]),
        ("kotlin", "if (a) track(1)\nwhen (x) { else -> y() }", ["track", "y"]),
        ("swift", "guard (a) else { return }\nif (a) { track(1) }", ["track"]),
        ("java", "synchronized (lock) { track(1); } catch (E e) { y(); }", ["track", "y"]),
        ("objc", "@synchronized (self) h();", ["h"]),
    ],
)
def test_a_control_keyword_is_never_a_callee(
    language: str, source: str, callees: list[str]
) -> None:
    """`if (a) track(1)` is one call; a `pattern: ".*"` spec used to match `if` too."""
    assert _callees(source, language) == callees


@pytest.mark.parametrize(
    ("language", "source", "callees"),
    [
        # A function that happens to be named like a contextual keyword stays a call.
        ("ts", "of(1, 2); with(a);", ["of", "with"]),
        # After a dot it is a member: a Swift implicit member, a TS property.
        ("swift", "let x: Foo = .for(a)", ["for"]),
        ("ts", "lib.if(1)", ["lib.if"]),
    ],
)
def test_a_keyword_named_member_or_function_is_still_a_call(
    language: str, source: str, callees: list[str]
) -> None:
    assert _callees(source, language) == callees


@pytest.mark.parametrize(
    ("language", "source", "callees"),
    [
        # `->` opens a Kotlin `when` branch and a Kotlin/Java lambda body: calls.
        (
            "kotlin",
            """
            when (screen) {
                Screen.HOME -> analytics.track("home")
                else -> analytics.track("other")
            }
            """,
            ["analytics.track", "analytics.track"],
        ),
        ("kotlin", 'items.forEach { item -> analytics.track("seen") }', ["analytics.track"]),
        (
            "java",
            'items.forEach(item -> analytics.track("seen"));',
            ["items.forEach", "analytics.track"],
        ),
        # In Swift `->` ends a signature, so what follows is a type, not a call.
        ("swift", "func make() -> Wrapper(x)", []),
        # Kotlin labelled return, and the TS/JS keywords that precede an expression.
        ("kotlin", 'items.forEach { return@forEach analytics.track("x") }', ["analytics.track"]),
        ("ts", 'export default analytics.track("x");', ["analytics.track"]),
    ],
)
def test_calls_after_arrows_labels_and_expression_keywords_are_found(
    language: str, source: str, callees: list[str]
) -> None:
    assert _callees(source, language) == callees


@pytest.mark.parametrize(
    "branch",
    ['await analytics.track("a")', '!analytics.track("a")', '(analytics.track("a"))'],
)
def test_a_ternary_branch_is_a_call_not_a_typed_declaration(branch: str) -> None:
    source = f'const sent = ready ? {branch} : analytics.track("b");'
    assert _callees(source, "ts") == ["analytics.track", "analytics.track"]


def test_case_name_accessors_are_language_aware(tmp_path: Path) -> None:
    """Kotlin/Java ``name`` and Swift ``description`` read the case's IDENTIFIER."""
    root = _repo(
        tmp_path,
        {
            "Tracking/Category.kt": """
                enum class Category(val value: String) { HOME("home_screen"), SETTINGS("settings") }
            """,
            "Tracking/Category.java": """
                enum Screen { MAIN("main_screen"); }
            """,
            "Tracking/Category.swift": """
                enum Tab: String { case home = "home_tab", feed }
            """,
            "Feature/Home.kt": """
                fun a() {
                    analytics.track(Category.HOME.name)
                    analytics.track(Category.HOME.value)
                    analytics.track(user.name)
                }
            """,
            "Feature/Home.java": """
                class H { void a() {
                    analytics.track(Screen.MAIN.name());
                    analytics.track(Screen.MAIN.value());
                } }
            """,
            "Feature/Home.swift": """
                func a() {
                    analytics.track(Tab.home.description)
                    analytics.track(Tab.home.rawValue)
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        enums: [{file: "Tracking/*"}]
        sources: ["Feature/**"]
        event_types:
          legacy:
            calls: [{function: "analytics.track", name_arg: 0}]
        """,
    )
    names = {(item.origin.path, item.origin.line): item.name for item in scan(config).items}
    assert names == {
        ("Feature/Home.java", 2): "MAIN",
        ("Feature/Home.java", 3): "main_screen",
        ("Feature/Home.kt", 2): "HOME",
        ("Feature/Home.kt", 3): "home_screen",
        # Not an enum case: a runtime value, never the word "user" or "name".
        ("Feature/Home.kt", 4): None,
        ("Feature/Home.swift", 2): "home",
        ("Feature/Home.swift", 3): "home_tab",
    }


def test_globs_understand_double_star_and_alternation() -> None:
    assert glob_regex("Sources/**/*.swift").fullmatch("Sources/A/B/c.swift")
    assert glob_regex("Sources/**/*.swift").fullmatch("Sources/c.swift")
    assert not glob_regex("Sources/*.swift").fullmatch("Sources/A/c.swift")
    assert glob_regex("src/**/*.{ts,tsx}").fullmatch("src/x/y.tsx")


@pytest.mark.parametrize(
    ("pattern", "path", "matched"),
    [
        ("{web/**,lib/**}", "web/b.ts", True),
        ("{web/**,lib/**}", "lib/x/c.ts", True),
        ("{web/**,lib/**}", "src/a.ts", False),
        ("{src/**,web/**}", "src/a.ts", True),
        ("**/{*.test,*.spec}.ts", "a/x.test.ts", True),
        ("**/{*.test,*.spec}.ts", "x.spec.ts", True),
        ("**/{*.test,*.spec}.ts", "a/x.ts", False),
        ("{a,{b,c}/d}/x", "c/d/x", True),
        ("{a,b", "{a,b", True),
    ],
)
def test_a_glob_inside_braces_is_a_glob(pattern: str, path: str, matched: bool) -> None:
    assert bool(glob_regex(pattern).fullmatch(path)) is matched


def test_sources_and_excludes_take_globs_inside_braces(tmp_path: Path) -> None:
    for relative in ("src/a.ts", "web/b.ts", "lib/c.ts"):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text('analytics.track("x")\n', encoding="utf-8")

    def files(extra: str) -> set[str]:
        text = f"project: demo\n{extra}event_types:\n  track: {{preset: segment_track}}\n"
        config = parse(yamlish.loads(text), path=None, base=tmp_path)
        return {item.origin.path for item in scan(config).items}

    assert files('exclude: ["{web/**,lib/**}"]\n') == {"src/a.ts"}
    assert files('sources: ["{src/**,web/**}"]\n') == {"src/a.ts", "web/b.ts"}


# --- a project's own wrapper: Swift, multi-line, enum shorthand -----------------------
SWIFT_ENUMS = """
enum AppEvents {
    enum Category: String {
        case home
        case mapScreen = "map_screen"
    }
    enum Action: String {
        case open, close = "closed"
    }
}
"""

SWIFT_FEATURE = """
final class HomeView {
    var index = 0
    func didAppear() {
        Analytics.shared.log(
            category: .home,
            action: .open,
            label: "card",
            properties: ["source": "feed", "position": index]
        )
        Analytics.shared.log(category: AppEvents.Category.mapScreen.rawValue,
                             action: AppEvents.Action.close.rawValue,
                             label: dynamicLabel)
    }
}
"""

WRAPPER_CONFIG = """
project: demo
enums:
  - file: "Tracking/*.swift"
    languages: [swift]
sources: ["Feature/**"]
event_types:
  se:
    calls:
      - function: "Analytics.shared.log"
        args: {category: category, action: action, label: label, properties: properties}
      - objc_selector: "trackWithCategory:action:label:"
"""


def test_multi_line_wrapper_calls_resolve_enum_shorthand_from_another_file(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {"Tracking/AppEvents.swift": SWIFT_ENUMS, "Feature/HomeView.swift": SWIFT_FEATURE},
    )
    outcome = scan(_config(root, WRAPPER_CONFIG))
    assert _summary(outcome.items) == [
        {
            "at": "Feature/HomeView.swift:4",
            "type": "se",
            "name": None,
            "fields": {"category": "home", "action": "open", "label": "card"},
            "properties": {"source": "feed", "position": None},
        },
        {
            "at": "Feature/HomeView.swift:10",
            "type": "se",
            "name": None,
            "fields": {"category": "map_screen", "action": "closed", "label": None},
            "properties": None,
        },
    ]
    # Only the scanned sources are counted; the enum file is read for its values.
    assert outcome.files == 1
    assert outcome.items[1].dynamic == ("label",)
    assert outcome.items[0].origin.column == 9


def test_shorthand_shared_by_two_enums_is_disambiguated_by_the_field(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "Tracking/Events.swift": """
                enum Category: String { case home = "home_category" }
                enum Action: String { case home = "go_home" }
            """,
            "Feature/Home.swift": """
                func tap() {
                    Analytics.shared.log(category: .home, action: .home, label: nil)
                }
            """,
        },
    )
    [item] = scan(_config(root, WRAPPER_CONFIG)).items
    # `label: nil` is "no label", not "a label unknown until runtime".
    assert dict(item.fields) == {"category": "home_category", "action": "go_home"}


def test_a_function_is_looked_up_only_in_its_own_language(tmp_path: Path) -> None:
    """A Kotlin `genericName()` must not read a Swift `func genericName()` elsewhere."""
    root = _repo(
        tmp_path,
        {
            "ios/Names.swift": """
                func genericName() -> String {
                    return "swift_screen"
                }
                func show() {
                    track(genericName())
                }
            """,
            "android/Screen.kt": """
                fun send() {
                    track(genericName())
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          screen: {calls: [{function: "track", positional: [name]}]}
        """,
    )

    names = {item.origin.path: item.name for item in scan(config).items}

    assert names == {"ios/Names.swift": "swift_screen", "android/Screen.kt": None}


@pytest.mark.parametrize(
    ("language", "source", "readable", "mutable"),
    [
        (
            "kotlin",
            """
            object ScreenTracker {
                var currentScreen = ""
                val home = "home"
                const val settings = "settings"
            }
            """,
            [["ScreenTracker", "home"], ["ScreenTracker", "settings"]],
            [["ScreenTracker", "currentScreen"]],
        ),
        (
            "swift",
            """
            enum Screens {
                static var current = ""
                static let home = "home"
            }
            var lastScreen = "launch"
            let start = "start"
            """,
            [["Screens", "home"], ["start"]],
            [["Screens", "current"], ["lastScreen"]],
        ),
        (
            "java",
            """
            class Screens {
                public static final String HOME = "home";
                public static String current = "";
                private String draft = "draft";
            }
            """,
            [["Screens", "HOME"]],
            [["Screens", "current"], ["Screens", "draft"]],
        ),
        (
            "ts",
            """
            export const home = "home";
            export let screen = "home";
            export var legacy = "legacy";
            """,
            [["home"]],
            [["screen"], ["legacy"]],
        ),
    ],
    ids=["kotlin", "swift", "java", "ts"],
)
def test_only_declarations_that_cannot_be_reassigned_are_read_as_constants(
    language: str, source: str, readable: list[list[str]], mutable: list[list[str]]
) -> None:
    """A `var` holds what was last assigned at runtime, not its initial value.

    Reading `var currentScreen = ""` as a constant checked an empty event name
    (a false error); `export let screen = "home"` checked "home" (a false pass).
    """
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(textwrap.dedent(source), language), language)

    assert all(symbols.resolve(path) is not None for path in readable)
    assert [symbols.resolve(path) for path in mutable] == [None] * len(mutable)


def test_a_reference_resolves_on_the_longest_suffix_it_shares_with_a_constant() -> None:
    symbols = SymbolIndex()
    symbols.add(("Screen", "Open"), "screen_open", member=True)
    symbols.add(("Tab", "Open"), "tab_open", member=True)
    symbols.add(("Events", "Screen", "Open"), "events_open", member=True)
    symbols.add(("Other", "Screen", "Open"), "other_open", member=True)
    symbols.add(("Open",), "open", member=False)
    symbols.add_case(("Screen", "Open"))
    # Three constants end in `Screen.Open`, one in `Events.Screen.Open`.
    assert symbols.resolve(["Events", "Screen", "Open"]) == "events_open"
    assert symbols.resolve(["Screen", "Open"]) is None
    assert symbols.resolve(["Events", "Tab", "Open"]) == "tab_open"
    assert symbols.resolve(["Other", "Open"]) is None
    # A bare name reads the file-scope constants only, Swift's `.Open` every member.
    assert symbols.resolve(["Open"]) == "open"
    assert symbols.resolve(["Open"], shorthand=True) is None
    assert symbols.resolve(["Open"], shorthand=True, hint="tab") == "tab_open"
    # A case-name accessor reads the identifier of a case it knows.
    assert symbols.resolve(["Screen", "Open", "name"], language="kotlin") == "Open"
    assert symbols.resolve(["Tab", "Open", "name"], language="kotlin") is None


def test_the_objc_selector_form_maps_each_part_to_its_field(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "Feature/SettingsController.m": """
                #import "Analytics.h"
                static NSString *const kCategorySettings = @"settings";

                @implementation SettingsController
                - (void)viewDidAppear:(BOOL)animated {
                    [super viewDidAppear:animated];
                    [[Analytics shared] trackWithCategory:kCategorySettings
                                                 action:@"open"
                                                  label:[self labelText]];
                }
                @end
            """
        },
    )
    [item] = scan(_config(root, WRAPPER_CONFIG)).items
    assert item.origin.line == 7
    assert item.origin.snippet == "trackWithCategory:action:label:"
    assert dict(item.fields) == {"category": "settings", "action": "open", "label": None}


# --- legacy flat events: interpolated names and names from a function ---------------------
def test_legacy_names_interpolate_and_come_from_functions(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "Feature/Paywall.swift": """
                struct Paywall {
                    let sheetId: String
                    func show() {
                        Analytics.shared.logEvent("promo_sheet_\\(sheetId)_shown",
                                                  parameters: ["plan": "annual"])
                        Analytics.shared.logEvent(eventName(for: .trial))
                    }
                    func eventName(for kind: Kind) -> String {
                        switch kind {
                        case .trial: return "trial_started"
                        case .renewal: return "renewal_started"
                        }
                    }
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
            calls: [{function: "Analytics.shared.logEvent", name_arg: 0}]
        """,
    )
    assert _summary(scan(config).items) == [
        {
            "at": "Feature/Paywall.swift:4",
            "type": "legacy",
            "name": "promo_sheet_${sheetId}_shown",
            "fields": {},
            "properties": {"plan": "annual"},
        },
        # One item per string the function can return.
        {
            "at": "Feature/Paywall.swift:6",
            "type": "legacy",
            "name": "trial_started",
            "fields": {},
            "properties": None,
        },
        {
            "at": "Feature/Paywall.swift:6",
            "type": "legacy",
            "name": "renewal_started",
            "fields": {},
            "properties": None,
        },
    ]


def test_a_call_with_nothing_knowable_is_reported_not_sent(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"Feature/A.swift": "func f() { Analytics.shared.logEvent(name) }\n"})
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy: {calls: [{function: "Analytics.shared.logEvent", name_arg: 0}]}
        """,
    )
    [item] = scan(config).items
    assert item.sendable is False
    assert item.dynamic == ("name",)


# --- SDK presets in TypeScript and Kotlin ----------------------------------------------
PRESET_CONFIG = """
project: demo
event_types:
  track: {preset: segment_track}
  amp: {preset: amplitude_log_event}
  se: {preset: snowplow_structured}
"""


def test_segment_amplitude_and_snowplow_presets_in_typescript(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "web/src/checkout.ts": """
                import { analytics } from "./segment";
                import { trackStructEvent } from "@snowplow/browser-tracker";

                export function onCheckout(total: number) {
                  analytics.track("Checkout Started", { total, currency: "EUR" });
                  amplitude.getInstance().logEvent(`Plan ${planId} Selected`, { plan: planId });
                  trackStructEvent({ category: "checkout", action: "submit",
                                     label: 'card', value: 3 });
                }
            """
        },
    )
    assert _summary(scan(_config(root, PRESET_CONFIG)).items) == [
        {
            "at": "web/src/checkout.ts:5",
            "type": "track",
            "name": "Checkout Started",
            "fields": {},
            "properties": {"total": None, "currency": "EUR"},
        },
        {
            "at": "web/src/checkout.ts:6",
            "type": "amp",
            "name": "Plan ${planId} Selected",
            "fields": {},
            "properties": {"plan": None},
        },
        {
            "at": "web/src/checkout.ts:7",
            "type": "se",
            "name": None,
            "fields": {"category": "checkout", "action": "submit", "label": "card", "value": "3"},
            "properties": None,
        },
    ]


def test_segment_amplitude_and_snowplow_presets_in_kotlin(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "android/Checkout.kt": """
                enum class EventCategory(val value: String) {
                    CHECKOUT("checkout"),
                    PROFILE("profile");
                }

                class Checkout(private val analytics: Analytics) {
                    fun submit(plan: String) {
                        analytics.track("Order Completed",
                            mapOf("plan" to plan, "currency" to "EUR"))
                        tracker.track(Structured(EventCategory.CHECKOUT.value, "submit")
                            .label("card").value(3.0))
                        amplitude.track(eventType = "Plan Selected",
                            eventProperties = mapOf("plan" to "annual"))
                    }
                }
            """
        },
    )
    assert _summary(scan(_config(root, PRESET_CONFIG)).items) == [
        {
            "at": "android/Checkout.kt:8",
            "type": "track",
            "name": "Order Completed",
            "fields": {},
            "properties": {"plan": None, "currency": "EUR"},
        },
        {
            "at": "android/Checkout.kt:10",
            "type": "se",
            "name": None,
            "fields": {"category": "checkout", "action": "submit", "label": "card", "value": "3.0"},
            "properties": None,
        },
        {
            "at": "android/Checkout.kt:12",
            "type": "amp",
            "name": "Plan Selected",
            "fields": {},
            "properties": {"plan": "annual"},
        },
    ]


def test_snowplow_screen_view_and_self_describing_in_swift(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Screens.swift": """
                func appear() {
                    _ = tracker.track(ScreenView(name: "Settings", screenId: UUID()))
                    _ = tracker.track(SelfDescribing(
                        schema: "iglu:com.example/button_click/jsonschema/1-0-0",
                        payload: ["button": "save"]))
                }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          page: {preset: snowplow_screen_view}
          custom: {preset: snowplow_self_describing}
        """,
    )
    summary = _summary(scan(config).items)
    assert [(row["type"], row["name"], row["fields"], row["properties"]) for row in summary] == [
        ("page", "Settings", {"id": None}, None),
        ("custom", "button_click", {}, {"button": "save"}),
    ]


def test_field_map_renames_preset_targets_to_the_plan_s_fields(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {"web/a.ts": 'trackStructEvent({ category: "c", action: "a" });\n'},
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          se:
            preset: snowplow_structured
            field_map: {category: se_category, action: se_action}
        """,
    )
    [item] = scan(config).items
    assert dict(item.fields) == {"se_category": "c", "se_action": "a"}


# --- config validation --------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("event_types: {se: {calls: [{function: x, pattern: y}]}}", "exactly one of"),
        ("event_types: {se: {preset: mixpanel}}", "unknown preset 'mixpanel'"),
        ("event_types: {se: {}}", "say how this event type is tracked"),
        ("event_types: {se: {calls: [{function: x, sepc: 1}]}}", "unknown key(s) sepc"),
        ("event_types: {se: {calls: [{objc_selector: logEvent}]}}", "not a selector"),
        ("event_types: {se: {calls: [{pattern: '('}]}}", "not a valid regex"),
        ("event_types: {se: {calls: [{function: x, args: {a: 'b:c'}}]}}", "is not a target"),
        (
            "event_types: {se: {calls: [{function: x, languages: [cobol]}]}}",
            "'cobol' is not one of",
        ),
        ("projct: demo", "unknown key(s) projct"),
    ],
)
def test_config_mistakes_are_usage_errors_naming_the_key(
    tmp_path: Path, body: str, message: str
) -> None:
    with pytest.raises(TriplConfigError) as excinfo:
        parse(yamlish.loads(body), path=None, base=tmp_path)
    assert message in str(excinfo.value)
    assert excinfo.value.exit_code == 2


def test_the_yaml_subset_reads_the_documented_config_shape() -> None:
    document = yamlish.loads(
        textwrap.dedent(
            """
            project: my-app   # trailing comment
            branch: null
            sources: ["Sources/**", 'web/src/**']
            event_types:
              se:
                calls:
                  - function: "Analytics.shared.log"   # or pattern:
                    args: {category: category,
                           action: action}
                    positional: [category, action, label]
                  - objc_selector: "trackWithCategory:action:label:"
              page: {preset: snowplow_screen_view}
              legacy:
                calls:
                - {function: "Analytics.shared.logEvent", name_arg: 0}
            """
        )
    )
    assert document == {
        "project": "my-app",
        "branch": None,
        "sources": ["Sources/**", "web/src/**"],
        "event_types": {
            "se": {
                "calls": [
                    {
                        "function": "Analytics.shared.log",
                        "args": {"category": "category", "action": "action"},
                        "positional": ["category", "action", "label"],
                    },
                    {"objc_selector": "trackWithCategory:action:label:"},
                ]
            },
            "page": {"preset": "snowplow_screen_view"},
            "legacy": {"calls": [{"function": "Analytics.shared.logEvent", "name_arg": 0}]},
        },
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # An apostrophe inside a plain scalar opens no quote: the comment still ends it.
        ("set:\n  label: Rock 'n roll   # the genre\n", {"set": {"label": "Rock 'n roll"}}),
        ("a: it's # note\n", {"a": "it's"}),
        ("set: {label: Don't track}\n", {"set": {"label": "Don't track"}}),
        ("a: [x'y, 'q # r']\n", {"a": ["x'y", "q # r"]}),
        ("a: {b: \"c\", d: 'it''s'}  # c\n", {"a": {"b": "c", "d": "it's"}}),
        ("- 'x # y'  # z\n", ["x # y"]),
        ("'k # 1': v\n", {"k # 1": "v"}),
    ],
)
def test_the_yaml_subset_reads_apostrophes_in_plain_scalars(text: str, expected: object) -> None:
    assert yamlish.loads(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A flow collection over several lines: a quote after a line's `,` or at
        # its start opens a scalar, whose ` #` is no comment.
        ("names: [\n  \"a\", 'b # c'\n]\n", {"names": ["a", "b # c"]}),
        ("names: [\n  'b # c',  # note\n  d\n]\n", {"names": ["b # c", "d"]}),
        (
            "a: {k: 'v # w',\n  m: \"n # o\"}  # end\nb: 1\n",
            {"a": {"k": "v # w", "m": "n # o"}, "b": 1},
        ),
        ("a: [x,  # one\n  y]\n", {"a": ["x", "y"]}),
    ],
)
def test_the_yaml_subset_reads_quotes_on_a_flow_collections_later_lines(
    text: str, expected: object
) -> None:
    assert yamlish.loads(text) == expected


@pytest.mark.parametrize("text", ["a: &anchor 1", "a:\n\tb: 1", "a: 1\na: 2", "a: {b: 1"])
def test_the_yaml_subset_refuses_what_it_does_not_support(text: str) -> None:
    with pytest.raises(yamlish.YamlError):
        yamlish.loads(text)


def test_the_yaml_writer_writes_what_the_reader_reads_back() -> None:
    items = [
        {"function": "a.b", "args": {"x": None, "event.data": "name:iglu"}, "object_arg": 0},
        {"pattern": r"(?:[\w$.]*\.)?track", "receiver": "(?i)a|b # not a comment"},
        {"objc_selector": "track:", "positional": ["true", "Null", "1", "1.5", "~", "x y", ""]},
        {},
    ]
    text = yamlish.dump_sequence(items)
    assert yamlish.loads(text) == items
    # Plain only when the reader keeps the word the same string.
    assert text.splitlines()[:2] == [
        "- function: a.b",
        '  args: {x: null, event.data: "name:iglu"}',
    ]
    assert '["true", "Null", "1", "1.5", "~", "x y", ""]' in text


# --- why a value was not read (`tripl check --list`) ---------------------------------
_INDEX = """
object Events {
    object Name {
        const val Open = "open"
        const val Promo = "promo_%s_shown"
    }
}
"""


def _evaluated(language: str, source: str) -> Value:
    """The first argument of the ``track(…)`` call (or ``track:`` message) in ``source``.

    Read as ``tripl check --list`` reads it: a dynamic value says why.
    """
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(_INDEX, "kotlin"), "kotlin")
    tokens = tokenize(source, language)
    call = next(
        call
        for call in find_calls(tokens, language, source)
        if call.selector == "track:" or call.callee.endswith("track")
    )
    return Evaluator(symbols, language, explain=True).evaluate(call.args[0].tokens)


@pytest.mark.parametrize(
    ("language", "argument", "reason", "expression"),
    [
        ("kotlin", "event", "variable", "event"),
        ("kotlin", "action.event", "variable", "action.event"),
        ("kotlin", "_private", "variable", "_private"),
        ("ts", "$event", "variable", "$event"),
        ("kotlin", "HOME_SCREEN", "unknown_constant", "HOME_SCREEN"),
        ("kotlin", "_Foo", "unknown_constant", "_Foo"),
        ("kotlin", "Analytics.Event.Foo", "unknown_constant", "Analytics.Event.Foo"),
        ("swift", ".home", "unknown_constant", ".home"),
        # Apple's and Google's `k` prefix names a constant; `kind` is a variable.
        ("objc", "kFIREventSelectContent", "unknown_constant", "kFIREventSelectContent"),
        ("kotlin", "kind", "variable", "kind"),
        # A format is told from its shape, whatever the receiver; one the scan
        # does not fill in shows its template when the format string reads as text.
        ("kotlin", '"%.2f_x".format(v)', "format", "format of %.2f_x"),
        ("kotlin", "Events.Name.Promo.format(*ids)", "format", "format of promo_%s_shown"),
        ("kotlin", "Unknown.Thing.format(id)", "format", "Unknown.Thing.format(id)"),
        ("java", 'String.format(Locale.US, "%x_x", x)', "format", "format of %x_x"),
        ("swift", 'String(format: "%@_x", arguments: ids)', "format", "format of %@_x"),
        ("ts", '"%s_x".format(id)', "format", "format of %s_x"),
        # `[…]` is a message only in Objective-C; in Swift and TypeScript, a literal.
        ("swift", '[stringWithFormat: "%@_x", 1]', "expression", '[stringWithFormat: "%@_x", 1]'),
        ("ts", '[c ? stringWithFormat : "%s"]', "expression", '[c ? stringWithFormat : "%s"]'),
        # A member call binds tighter than an operator: there `y` alone is
        # formatted, and only parentheses make the sum the receiver.
        ("kotlin", '"a" + null + y.format(z)', "concatenation", '"a" + null + y.format(z)'),
        ("kotlin", "name ?: y.format(z)", "conditional", "name ?: y.format(z)"),
        ("kotlin", "flag && y.format(z)", "expression", "flag && y.format(z)"),
        ("kotlin", '("a_" + id).format(z)', "format", "format of a_${id}"),
        # A comparison, a shift and an operator written as a word bind looser too.
        ("kotlin", "a < b.format(c)", "expression", "a < b.format(c)"),
        ("kotlin", "a > b.format(c)", "expression", "a > b.format(c)"),
        ("kotlin", "a >> b.format(c)", "expression", "a >> b.format(c)"),
        ("kotlin", "a to b.format(c)", "expression", "a to b.format(c)"),
        ("kotlin", "a and b.format(c)", "expression", "a and b.format(c)"),
        ("kotlin", "a or b.format(c)", "expression", "a or b.format(c)"),
        ("kotlin", "a shl b.format(c)", "expression", "a shl b.format(c)"),
        ("kotlin", "a in b.format(c)", "expression", "a in b.format(c)"),
        ("kotlin", "a !in b.format(c)", "expression", "a !in b.format(c)"),
        ("kotlin", "a is b.format(c)", "expression", "a is b.format(c)"),
        ("kotlin", "a !is b.format(c)", "expression", "a !is b.format(c)"),
        ("kotlin", "a!! to b.format(c)", "expression", "a!! to b.format(c)"),
        ("kotlin", '"k" to b.format(c)', "expression", '"k" to b.format(c)'),
        ("kotlin", "f(a) to b.format(c)", "expression", "f(a) to b.format(c)"),
        ("ts", "a instanceof b.format(c)", "expression", "a instanceof b.format(c)"),
        ("java", "a instanceof b.format(c)", "expression", "a instanceof b.format(c)"),
        ("swift", "a is b.format(c)", "expression", "a is b.format(c)"),
        # In Kotlin any name between two operands is an infix call, and a
        # label is an operand.
        ("kotlin", "a zip b.format(c)", "expression", "a zip b.format(c)"),
        ("kotlin", "a matches b.format(c)", "expression", "a matches b.format(c)"),
        ("kotlin", "this@Outer to b.format(c)", "expression", "this@Outer to b.format(c)"),
        # A range binds looser too: Kotlin's `..` and `..<`, Swift's `...` and `..<`.
        ("kotlin", "a..b.format(c)", "expression", "a..b.format(c)"),
        ("kotlin", "a..<b.format(c)", "expression", "a..<b.format(c)"),
        ("swift", "a...b.format(c)", "expression", "a...b.format(c)"),
        ("swift", "a..<b.format(c)", "expression", "a..<b.format(c)"),
        # A word operator binds looser than a call, too: no call of `f`.
        ("kotlin", "a to f()", "expression", "a to f()"),
        ("kotlin", "a..f()", "expression", "a..f()"),
        # Kotlin's words are no operators in Java or Objective-C, where a
        # cast ends in `)`; nor after a Kotlin annotation, which is no operand.
        ("java", "(String) to.format(c)", "format", "(String) to.format(c)"),
        ("objc", "(NSString *)step.format(c)", "format", "(NSString *)step.format(c)"),
        ("kotlin", '@Suppress("x") to.format(c)', "format", '@Suppress("x") to.format(c)'),
        ("kotlin", "@Keep to.format(c)", "format", "@Keep to.format(c)"),
        # Type arguments are no comparison, and a name spelled like a word
        # operator is a name.
        (
            "kotlin",
            "listOf<String>(a).first().format(c)",
            "format",
            "listOf<String>(a).first().format(c)",
        ),
        ("kotlin", "Foo<Bar>.TEMPLATE.format(c)", "format", "Foo<Bar>.TEMPLATE.format(c)"),
        (
            "kotlin",
            "Holder<List<Int>>.NAME.format(c)",
            "format",
            "Holder<List<Int>>.NAME.format(c)",
        ),
        ("kotlin", "Holder<*>.NAME.format(c)", "format", "Holder<*>.NAME.format(c)"),
        ("kotlin", "x.to.format(z)", "format", "x.to.format(z)"),
        ("kotlin", "x.step.format(z)", "format", "x.step.format(z)"),
        ("kotlin", "to.format(c)", "format", "to.format(c)"),
        ("kotlin", "step.format(c)", "format", "step.format(c)"),
        ("kotlin", "(a to b).format(c)", "format", "(a to b).format(c)"),
        ("kotlin", "(a < b).format(c)", "format", "(a < b).format(c)"),
        ("java", "Util.<String>pick(a).format(c)", "format", "Util.<String>pick(a).format(c)"),
        ("java", "new Foo<Bar>().format(c)", "format", "Foo<Bar>().format(c)"),
        ("ts", "pick<string>(a).format(c)", "format", "pick<string>(a).format(c)"),
        ("ts", "pick<A | B>(a).format(c)", "format", "pick<A | B>(a).format(c)"),
        ("ts", "<string>x.format(c)", "format", "<string>x.format(c)"),
        ("ts", "await to.format(c)", "format", "to.format(c)"),
        # Type arguments may hold literals, object and function types, and be
        # followed by a trailing lambda or an index.
        ("kotlin", "run<String> { s }.format(c)", "format", "run<String> { s }.format(c)"),
        ("kotlin", "foo<(Int) -> Unit>().format(c)", "format", "foo<(Int) -> Unit>().format(c)"),
        ("ts", 'pick<"a">(x).format(c)', "format", 'pick<"a">(x).format(c)'),
        ("ts", 'pick<"a" | "b">(x).format(c)', "format", 'pick<"a" | "b">(x).format(c)'),
        ("ts", "pick<{a: string}>(x).format(c)", "format", "pick<{a: string}>(x).format(c)"),
        (
            "ts",
            "pick<(a: string) => void>(x).format(c)",
            "format",
            "pick<(a: string) => void>(x).format(c)",
        ),
        ("ts", 'Foo<T>["k"].format(c)', "format", 'Foo<T>["k"].format(c)'),
        ("kotlin", "getMapTypeLog()", "function", "getMapTypeLog()"),
        # A conditional with a branch that is no constant.
        ("kotlin", 'if (flag) "a" else b', "conditional", 'if (flag) "a" else b'),
        (
            "kotlin",
            'when (x) { 1 -> "a" else -> "b" }',
            "conditional",
            'when (x) { 1 -> "a" else -> "b" }',
        ),
        ("ts", 'flag ? "a" : b', "conditional", 'flag ? "a" : b'),
        ("ts", 'flag ? "a" + x : "b"', "conditional", 'flag ? "a" + x : "b"'),
        ("kotlin", 'name ?: "fallback"', "conditional", 'name ?: "fallback"'),
        ("swift", 'name ?? "fallback"', "conditional", 'name ?? "fallback"'),
        ("kotlin", "Event.A + Params.B", "concatenation", "Event.A + Params.B"),
        # A map builder the dictionary reader rejects is no function call.
        ("kotlin", "mapOf(K, v)", "expression", "mapOf(K, v)"),
        ("kotlin", "x.name().lowercase()", "expression", "x.name().lowercase()"),
        ("kotlin", "list[0]", "expression", "list[0]"),
        # The span the evaluator reads: casts and wrapping parentheses are gone.
        ("kotlin", "(event as String)", "variable", "event"),
    ],
)
def test_a_value_the_scan_cannot_read_says_why(
    language: str, argument: str, reason: str, expression: str
) -> None:
    value = _evaluated(language, f"track({argument})")
    assert value.kind == "dynamic"
    assert (value.reason, value.expression) == (reason, expression)


@pytest.mark.parametrize("explain", [False, True])
@pytest.mark.parametrize(
    "argument", ["a to f()", "a in f()", "OPEN to f()", "x to Events.Name.Open", "a..f()"]
)
def test_an_operator_before_a_known_call_or_constant_is_not_read_as_it(
    argument: str, explain: bool
) -> None:
    """``a to f()`` is a pair, not ``f()``: the operator binds looser than the call.

    So a function or a constant the index reads is not read through one.
    """
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(_INDEX + 'fun f(): String = "from_f"\n', "kotlin"), "kotlin")
    source = f"track({argument})"
    call = next(c for c in find_calls(tokenize(source, "kotlin"), "kotlin", source))
    value = Evaluator(symbols, "kotlin", explain=explain).evaluate(call.args[0].tokens)
    assert value.kind == "dynamic"
    assert (value.reason, value.expression) == (("expression", argument) if explain else ("", ""))
    # The call and the constant alone still read.
    for alone, read in (("f()", "from_f"), ("Events.Name.Open", "open")):
        tokens = tokenize(alone, "kotlin")
        assert Evaluator(symbols, "kotlin", explain=explain).evaluate(tokens).text == read


def test_a_long_chain_of_comparisons_is_told_from_type_arguments_in_linear_time() -> None:
    """Every ``<`` of ``a < a < … .format(c)`` is weighed once, not once per ``<`` after it."""
    argument = "a" + " < a" * 20_000 + ".format(c)"
    started = time.perf_counter()
    value = _evaluated("kotlin", f"track({argument})")
    elapsed = time.perf_counter() - started
    assert value.reason == "expression"
    # About 0.3 s on a small ARM board; reading it in quadratic time took minutes.
    assert elapsed < 10


@pytest.mark.parametrize("builder", ["mapOf", "hashMapOf", "mutableMapOf"])
def test_a_kotlin_map_with_a_trailing_comma_reads_its_entries(builder: str) -> None:
    for written in (f'{builder}("a" to "x", "b" to 2,)', f'{builder}(\n"a" to "x",\n"b" to 2,\n)'):
        value = _evaluated("kotlin", f"track({written})")
        assert value.kind == "entries", written
        assert [(key, entry.text) for key, entry in value.entries] == [("a", "x"), ("b", "2")]
    # Only the last part may be empty: two commas in a row are no map.
    assert _evaluated("kotlin", f'track({builder}("a" to "x",,))').kind == "dynamic"


def test_an_objective_c_format_names_its_template() -> None:
    value = _evaluated("objc", '[tracker track:[NSString stringWithFormat:@"%@_%@", y]];')
    assert (value.reason, value.expression) == ("format", "format of %@_%@")


def _read_both_ways(language: str, argument: str, index: str = _INDEX) -> Value:
    """``argument`` read by plain ``tripl check`` and by ``--list``, which must agree."""
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(index, "kotlin"), "kotlin")
    tokens = tokenize(argument, language)
    plain = Evaluator(symbols, language).evaluate(tokens)
    listed = Evaluator(symbols, language, explain=True).evaluate(tokens)
    assert (plain, plain.text) == (listed, listed.text)
    return listed


@pytest.mark.parametrize(
    ("language", "argument", "name"),
    [
        # A hole is named after its argument, as a concatenation names one.
        ("kotlin", '"%s_x".format(id)', "${id}_x"),
        ("kotlin", "Events.Name.Promo.format(id)", "promo_${id}_shown"),
        ("kotlin", "Events.Name.Promo.formatted(sheet.id)", "promo_${id}_shown"),
        # An argument that reads as text is filled in.
        ("kotlin", "Events.Name.Promo.format(Events.Name.Open)", "promo_open_shown"),
        ("kotlin", '"%s_%d".format(Events.Name.Open, 3)', "open_3"),
        ("kotlin", '"%d%%_%s".format(7, x)', "7%_${x}"),
        ("kotlin", '"%s".format(id,)', "${id}"),
        ("kotlin", '"%s_x".format(Locale.US, id)', "${id}_x"),
        ("java", 'String.format(Locale.US, "%s_%d", screen.name, n)', "${name}_${n}"),
        ("java", 'String.format("%2$s_%1$s", a, b)', "${b}_${a}"),
        ("java", '"%1$s_%1$s".formatted(a)', "${a}_${a}"),
        ("swift", 'String(format: "%@_%ld", id, count)', "${id}_${count}"),
        ("swift", 'String(format: "%@_x", locale: .current, id)', "${id}_x"),
        ("swift", 'String(format: "%d_%u", 1, 2)', "1_2"),
        # A format inside a format is not filled in: it is a hole of the outer one.
        ("kotlin", '"%s_x".format("%s".format(id))', "${id}_x"),
    ],
)
def test_a_printf_style_format_is_filled_in(language: str, argument: str, name: str) -> None:
    value = _read_both_ways(language, argument)
    assert (value.kind, value.text, value.interpolated) == ("text", name, "${" in name)


def test_an_objective_c_format_is_filled_in() -> None:
    value = _evaluated("objc", '[tracker track:[NSString stringWithFormat:@"%@_x", y]];')
    assert (value.kind, value.text) == ("text", "${y}_x")


@pytest.mark.parametrize(
    ("language", "argument"),
    [
        # More or fewer arguments than conversions, or both kinds of position.
        ("kotlin", '"%s_%s".format(a)'),
        ("kotlin", '"%s".format(a, b)'),
        ("kotlin", '"x".format(a)'),
        ("java", 'String.format("%1$s_%s", a, b)'),
        # A conversion printed in a way the scan does not reproduce.
        ("kotlin", '"%S".format(a)'),
        ("kotlin", '"%05d".format(n)'),
        ("kotlin", '"%-5s".format(a)'),
        ("kotlin", '"%ld".format(n)'),
        ("java", 'String.format("%n%s", a)'),
        ("java", 'String.format("%tY", date)'),
        ("swift", 'String(format: "%.1f", ratio)'),
        ("kotlin", '"x%".format()'),
        # A number printed otherwise than it is written: 16, 8, 1.5.
        ("kotlin", '"e_%s".format(0x10)'),
        ("java", 'String.format("e_%d", 010)'),
        ("kotlin", '"e_%s".format(1.50)'),
        # An integer conversion given text, an argument that is nothing, a spread.
        ("kotlin", '"%d".format(Events.Name.Open)'),
        ("kotlin", '"%s".format(null)'),
        ("kotlin", '"%s".format(*args)'),
        ("swift", 'String(format: "%@", arguments: list)'),
        ("swift", 'String(format: "%@", with: x)'),
        # Not the language's printf: Swift has no `.format`, TypeScript no printf.
        ("swift", '"%@".format(x)'),
        ("ts", 'String.format("%s", x)'),
        # A format string that is not text, or a format of a format.
        ("kotlin", "pattern.format(x)"),
        ("kotlin", '"%s".format(a).format(b)'),
    ],
)
def test_a_format_the_scan_does_not_fill_in_stays_dynamic(language: str, argument: str) -> None:
    value = _read_both_ways(language, argument)
    assert (value.kind, value.reason) == ("dynamic", "format")


_CONSTANTS = """
object Events {
    const val Prefix = "screen_"
    const val Shown = "shown"
}
"""


@pytest.mark.parametrize(
    ("language", "argument", "name"),
    [
        ("kotlin", "Events.Prefix + Events.Shown", "screen_shown"),
        ("kotlin", "(Events.Prefix + Events.Shown) + Events.Shown", "screen_shownshown"),
        ("ts", "Events.Prefix + Events.Shown", "screen_shown"),
        # A format that reads as text is a constant part too.
        ("kotlin", 'Events.Prefix + "%s".format(id)', "screen_${id}"),
        ("kotlin", 'Events.Prefix + String.format("%s", id)', "screen_${id}"),
        # Next to a string literal, one number is joined as text.
        ("java", '"n_" + 1 + 2', "n_12"),
        ("java", '1 + "_x"', "1_x"),
    ],
)
def test_constants_joined_with_plus_are_read(language: str, argument: str, name: str) -> None:
    value = _read_both_ways(language, argument, _CONSTANTS)
    assert (value.kind, value.text) == ("text", name)


@pytest.mark.parametrize(
    ("language", "argument"),
    [
        # Without a string literal, a part not read may make `+` a sum.
        ("kotlin", "Events.Prefix + id"),
        ("kotlin", "a + b"),
        ("kotlin", "Events.Prefix + 1"),
        ("kotlin", "Events.Prefix + -1"),
        ("kotlin", "Events.Prefix + true"),
        ("kotlin", "Events.Prefix + null"),
        ("kotlin", "Events.Prefix + Unknown.Name"),
        # Two numbers in front of a string literal are a sum: `1 + 2 + "x"` is
        # "3x" in Java and TypeScript.
        ("java", '1 + 2 + "x"'),
        ("ts", '1 + 2 + "x"'),
        # So is one number next to a part not read: `count + 1 + "_items"` is
        # "6_items" when count is 5.
        ("ts", 'count + 1 + "_items"'),
        ("java", 'count + 1 + "_items"'),
        ("ts", '1 + count + "_items"'),
        ("kotlin", 'Events.Prefix + count + 1 + "_x"'),
        # Objective-C has no `+` for strings.
        ("objc", "Events.Prefix + Events.Shown"),
    ],
)
def test_a_concatenation_that_may_be_a_sum_stays_dynamic(language: str, argument: str) -> None:
    value = _read_both_ways(language, argument, _CONSTANTS)
    assert (value.kind, value.reason) == ("dynamic", "concatenation")


@pytest.mark.parametrize(
    ("language", "argument"),
    [
        ("ts", '"level_" + 2.0'),
        ("ts", '"retry_" + 0x10'),
        ("ts", '"v" + 1e3'),
        ("java", '"v" + 1.50'),
        ("java", '"v" + 010'),
        ("ts", "`retry_${0x10}`"),
        ("kotlin", '"v${1.50}"'),
        ("swift", '"v\\(1.50)"'),
        # A number a conditional's branch reads as is still a number.
        ("kotlin", '"v" + (if (beta) 1.50 else 2.50)'),
    ],
)
def test_a_number_printed_otherwise_than_written_is_not_joined(
    language: str, argument: str
) -> None:
    """``"v" + 1.50`` is ``v1.5`` at runtime, ``${0x10}`` is ``16``: not read as written."""
    value = _read_both_ways(language, argument, _CONSTANTS)
    assert value.text not in ("level_2.0", "retry_0x10", "v1e3", "v1.50", "v010")
    assert value.kind == "dynamic" or value.interpolated


@pytest.mark.parametrize(
    ("language", "argument", "name"),
    [
        ("ts", '"level_" + 2', "level_2"),
        ("java", '"v" + -1', "v-1"),
        ("ts", "`retry_${10}`", "retry_10"),
        ("ts", '"v" + "1.50"', "v1.50"),
    ],
)
def test_a_decimal_integer_or_a_string_literal_is_joined(
    language: str, argument: str, name: str
) -> None:
    value = _read_both_ways(language, argument, _CONSTANTS)
    assert (value.kind, value.text) == ("text", name)


_NUMBER_LIKE = """
object Build {
    const val Version = "2.0"
    const val Code = "007"
    const val Step = "step"
}
"""


@pytest.mark.parametrize(
    ("language", "argument", "name"),
    [
        # A string constant that only looks like a number is joined as written.
        ("kotlin", '"checkout_v" + Build.Version', "checkout_v2.0"),
        ("java", '"agent_" + Build.Code', "agent_007"),
        ("kotlin", '"checkout_v${Build.Version}"', "checkout_v2.0"),
        ("swift", '"agent_\\(Build.Code)"', "agent_007"),
        # A number after a string is joined to it, not added: `"step" + 1` is `step1`.
        ("java", 'Build.Step + 1 + "_done"', "step1_done"),
        ("ts", 'Build.Step + 1 + "_done"', "step1_done"),
        ("ts", '1 + Build.Step + "_done"', "1step_done"),
    ],
)
def test_a_string_constant_next_to_a_number_is_joined(
    language: str, argument: str, name: str
) -> None:
    value = _read_both_ways(language, argument, _NUMBER_LIKE)
    assert (value.kind, value.text) == ("text", name)


def _index(language: str, source: str) -> SymbolIndex:
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(textwrap.dedent(source), language), language)
    return symbols


def _read(symbols: SymbolIndex, language: str, argument: str) -> str | None:
    value = Evaluator(symbols, language).evaluate(tokenize(argument, language))
    return value.text if value.kind == "text" else None


def test_a_named_companion_objects_constants_are_the_outer_types_too() -> None:
    symbols = _index(
        "kotlin",
        """
        class Screen {
            companion object Keys {
                const val HOME = "home"
            }
        }
        class Other {
            companion object {
                const val OPEN = "open"
            }
        }
        """,
    )
    assert _read(symbols, "kotlin", "Screen.HOME") == "home"
    assert _read(symbols, "kotlin", "Screen.Keys.HOME") == "home"
    assert _read(symbols, "kotlin", "Keys.HOME") == "home"
    assert _read(symbols, "kotlin", "Other.OPEN") == "open"
    # Still no file-scope constant: a bare name is not read from any type.
    assert _read(symbols, "kotlin", "HOME") is None


def test_a_swift_computed_property_returning_a_literal_is_a_constant_of_its_type() -> None:
    symbols = _index(
        "swift",
        """
        enum Screens {
            static var paywall: String { "paywall_shown" }
            static var onboarding: String { return "onboarding" }
            class var legacy: String {
                get { "legacy" }
            }
            var plain: String { get { return "plain" } }
            static var templated: String { "a_\\(x)" }
            static var joined: String { "a" + suffix }
            static var stored: String = "stored"
            static var observed: String { didSet { print("x") } }
        }
        var name: String { "file_scope" }
        """,
    )
    assert _read(symbols, "swift", "Screens.paywall") == "paywall_shown"
    assert _read(symbols, "swift", "Screens.onboarding") == "onboarding"
    assert _read(symbols, "swift", "Screens.legacy") == "legacy"
    assert _read(symbols, "swift", ".plain") == "plain"
    for unread in ("templated", "joined", "stored", "observed"):
        assert _read(symbols, "swift", f"Screens.{unread}") is None, unread
    # A property is no function: nothing named after one reads as a call, and a
    # file-scope one is not read, so `log(name)` anywhere in the run stays dynamic.
    assert ("swift", "name") not in symbols.functions
    assert ("swift", "paywall") not in symbols.functions
    assert _read(symbols, "swift", "name") is None
    assert _read(symbols, "swift", "name()") is None
    assert _read(symbols, "kotlin", "name") is None


def test_a_function_with_effects_or_a_throws_clause_is_read() -> None:
    swift = _index(
        "swift",
        """
        func eventName() async throws -> String { return "a" }
        func typed() throws(LogError) -> String { "b" }
        func rethrowing(_ f: () throws -> Void) rethrows -> String { return "c" }
        func generic<T>(_ x: T) -> String where T: Equatable { return "d" }
        func notString() async throws -> Int { return 1 }
        """,
    )
    assert _read(swift, "swift", "try await eventName()") == "a"
    assert _read(swift, "swift", "try typed()") == "b"
    assert _read(swift, "swift", "try rethrowing { }") is None  # a trailing closure
    assert _read(swift, "swift", "rethrowing(f)") == "c"
    assert _read(swift, "swift", "generic(1)") == "d"
    assert _read(swift, "swift", "notString()") is None
    java = _index(
        "java",
        """
        class Names {
            static String opened() throws IOException, java.lang.IllegalStateException {
                return "opened";
            }
            String closed() throws IOException { return x; }
        }
        """,
    )
    assert _read(java, "java", "opened()") == "opened"
    assert _read(java, "java", "closed()") is None


def test_typescript_nested_objects_and_static_readonly_members_are_read() -> None:
    symbols = _index(
        "ts",
        """
        export const Events = {
            Screen: { Home: "home", Deep: { Inner: "inner" } },
            Click: "click",
        } as const;
        export class Names<T extends { id: string }> extends Base {
            static readonly Open = "open";
            public static readonly Closed: string = "closed";
            static Mutable = "mutable";
            readonly instance = "instance";
            static readonly Joined = "a" + suffix;
            method() { const Hidden = "hidden"; }
        }
        """,
    )
    assert _read(symbols, "ts", "Events.Screen.Home") == "home"
    assert _read(symbols, "ts", "Events.Screen.Deep.Inner") == "inner"
    assert _read(symbols, "ts", "Events.Click") == "click"
    assert _read(symbols, "ts", "Names.Open") == "open"
    assert _read(symbols, "ts", "Names.Closed") == "closed"
    for unread in ("Mutable", "instance", "Joined", "Hidden"):
        assert _read(symbols, "ts", f"Names.{unread}") is None, unread


_BARE_CONFIG = """
project: demo
event_types:
  legacy: {calls: [{function: "Tracker.log", name_arg: 0}]}
"""


def test_a_constant_named_inside_its_own_type_is_read(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "src/Screen.kt": """
                class Screen {
                    companion object {
                        const val HOME = "home"
                    }
                    fun show() {
                        Tracker.log(HOME)
                    }
                    fun shadowed(HOME: String) {
                        Tracker.log(HOME)
                    }
                    fun local() {
                        val HOME = compute()
                        Tracker.log(HOME)
                    }
                    inner class Row {
                        fun tap() {
                            Tracker.log(HOME)
                            Tracker.log("${HOME}_tapped")
                        }
                    }
                }
                class Other {
                    fun show() {
                        Tracker.log(HOME)
                    }
                }
            """,
            "src/Names.java": """
                class Names {
                    static final String OPEN = "open";
                    void open() {
                        Tracker.log(OPEN);
                    }
                }
            """,
            "src/Screens.swift": """
                struct Screens {
                    static let home = "swift_home"
                    func show() {
                        Tracker.log(Self.home)
                        Tracker.log(home)
                    }
                }
                func free() {
                    Tracker.log(Self.home)
                }
            """,
        },
    )
    items = _summary(scan(_config(root, _BARE_CONFIG)).items)
    assert [(item["at"], item["name"]) for item in items] == [
        ("src/Names.java:4", "open"),
        ("src/Screen.kt:6", "home"),
        ("src/Screen.kt:9", None),
        ("src/Screen.kt:13", None),
        ("src/Screen.kt:17", "home"),
        # Inside an interpolation the name is looked up where its string is.
        ("src/Screen.kt:18", "home_tapped"),
        ("src/Screen.kt:24", None),
        ("src/Screens.swift:4", "swift_home"),
        # A bare Swift name is never a static member: that needs `Self.`.
        ("src/Screens.swift:5", None),
        ("src/Screens.swift:9", None),
    ]


def test_a_type_s_own_constant_wins_over_a_file_scope_one(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "src/Top.kt": 'const val HOME = "top"\n',
            "src/Screen.kt": """
                class Screen {
                    companion object {
                        const val HOME = "home"
                    }
                    fun show() {
                        Tracker.log(HOME)
                    }
                }
                class Other {
                    fun show() {
                        Tracker.log(HOME)
                    }
                }
            """,
        },
    )
    items = _summary(scan(_config(root, _BARE_CONFIG)).items)
    assert [(item["at"], item["name"]) for item in items] == [
        ("src/Screen.kt:6", "home"),
        ("src/Screen.kt:11", "top"),
    ]


def test_a_plain_reference_keeps_its_path_and_a_long_expression_is_cut() -> None:
    assert _evaluated("kotlin", "track(action?.event)").path == ("action", "event")
    # Swift's `.home` names a case of the type the call expects, never a name in scope.
    assert _evaluated("swift", "track(.home)").path == ()
    assert _evaluated("kotlin", "track(getMapTypeLog())").path == ()
    chained = ".".join(f"step{number}()" for number in range(20))
    value = _evaluated("kotlin", f"track({chained})")
    assert value.reason == "expression"
    assert len(value.expression) == EXPRESSION_MAX
    assert value.expression.endswith("...")


def test_why_a_value_was_not_read_never_changes_what_it_is() -> None:
    """``reason``, ``expression`` and ``path`` describe a value; equality ignores them."""
    one = Value("dynamic", hint="event", reason="variable", expression="event", path=("event",))
    other = Value("dynamic", hint="event", reason="format", expression="x.format(y)")
    assert one == other
    assert hash(one) == hash(other)
    # Interpolated text is text, not a value the scan could not read.
    template = _evaluated("ts", "track(`${screen}_shown`)")
    assert (template.kind, template.text, template.reason) == ("text", "${screen}_shown", "")


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """How often ``Evaluator.evaluate`` reads each span from now on, by its tokens' text."""
    reads: Counter[str] = Counter()
    evaluate = Evaluator.evaluate

    def counted(self: Evaluator, tokens: Sequence[Token], *, field: str | None = None) -> Value:
        reads["".join(token.text for token in tokens)] += 1
        return evaluate(self, tokens, field=field)

    monkeypatch.setattr(Evaluator, "evaluate", counted)
    return reads


def test_a_concatenation_ending_in_a_format_reads_each_operand_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saying why ``"a" + (…) + null + y.format(z)`` is not read reads nothing again."""
    argument = "x"
    for _ in range(12):
        argument = f'"a" + ({argument}) + null + y.format(z)'
    reads = _count_reads(monkeypatch)
    value = _evaluated("kotlin", f"track({argument})")
    # Twice per level would be 4096 reads of the innermost operand.
    assert (value.reason, reads["(x)"]) == ("concatenation", 1)


@pytest.mark.parametrize(
    ("language", "opening", "inner", "closing", "plain", "explained"),
    [
        # The whole and its format string; `--list` reads the format string
        # again for the template it shows.
        ("kotlin", "", "x", ".format(a)", 2, 3),
        ("java", "String.format(Locale.US, ", '"%s"', ", y)", 2, 3),
        ("swift", "String(format: ", '"%@"', ", y)", 2, 3),
        ("objc", "[NSString stringWithFormat:", '@"%@"', ", y]", 2, 3),
        # The format string `("a" + …)` is read, with its operands; the format
        # among them is not filled in, so the string has no `%` for `z`.
        ("kotlin", '("a" + ', "x", ").format(z)", 4, 7),
    ],
)
def test_reading_a_format_string_never_nests(
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    opening: str,
    inner: str,
    closing: str,
    plain: int,
    explained: int,
) -> None:
    """The formats inside a format are not read in turn, however many there are."""
    argument = opening * 1000 + inner + closing * 1000
    counted = _count_reads(monkeypatch)
    value = Evaluator(SymbolIndex(), language).evaluate(tokenize(argument, language))
    assert (value.kind, sum(counted.values())) == ("dynamic", plain)
    counted.clear()
    evaluator = Evaluator(SymbolIndex(), language, explain=True)
    value = evaluator.evaluate(tokenize(argument, language))
    assert (value.kind, value.reason, sum(counted.values())) == ("dynamic", "format", explained)


def test_a_format_string_nested_past_the_stack_is_not_read() -> None:
    nested = '"a" + (' * 1000 + "x" + ")" * 1000
    evaluator = Evaluator(SymbolIndex(), "kotlin", explain=True)
    value = evaluator.evaluate(tokenize(f"({nested}).format(z)", "kotlin"))
    assert (value.kind, value.reason) == ("dynamic", "format")


def test_a_swift_literal_that_names_a_format_selector_is_read_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In Swift ``[stringWithFormat: x, 1]`` is a literal, not a message: nothing is read again."""
    argument = "x"
    for _ in range(12):
        argument = f"[stringWithFormat: {argument}, 1]"
    reads = _count_reads(monkeypatch)
    value = _evaluated("swift", f"track({argument})")
    # Reading each level's `x` as a format string would read it 13 times.
    assert (value.reason, reads["x"]) == ("expression", 1)


def test_only_an_explaining_evaluator_works_out_why_a_value_was_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain ``tripl check`` gives up on a value with its hint alone; ``--list`` explains it."""
    # `%x` is a conversion the scan does not fill in.
    tokens = tokenize('String.format("%x_x", y)', "java")
    reads = _count_reads(monkeypatch)
    plain = Evaluator(SymbolIndex(), "java").evaluate(tokens)
    assert (plain.kind, plain.hint, plain.reason, plain.expression, plain.path) == (
        "dynamic",
        "format",
        "",
        "",
        (),
    )
    # The whole, and the format string to fill it in.
    assert sum(reads.values()) == 2
    explained = Evaluator(SymbolIndex(), "java", explain=True).evaluate(tokens)
    assert (explained.reason, explained.expression) == ("format", "format of %x_x")
    # The same two, and the format string again for the `expression` `--list` shows.
    assert sum(reads.values()) == 5
    assert explained == plain


@pytest.mark.parametrize(
    "argument",
    [
        # One per place the evaluator gives up: a name, a path, names that are
        # no plain path (an infix call), a character literal (a number it
        # cannot read) alone and negated, a concatenation with an operand that
        # is no text, a function the index does not read, and any other
        # expression.
        "event",
        "action.event",
        "a to b",
        "'a'",
        "-'a'",
        '"a" + null',
        "names()",
        "x.name().lowercase()",
    ],
)
def test_plain_check_gives_up_on_a_value_with_no_reason(
    monkeypatch: pytest.MonkeyPatch, argument: str
) -> None:
    explained = 0
    unread = Evaluator._unread

    def counted(self: Evaluator, *args: Any, **kwargs: Any) -> Value:
        nonlocal explained
        explained += 1
        return unread(self, *args, **kwargs)

    monkeypatch.setattr(Evaluator, "_unread", counted)
    tokens = tokenize(argument, "kotlin")
    plain = Evaluator(SymbolIndex(), "kotlin").evaluate(tokens)
    assert (plain.kind, plain.reason, plain.expression, plain.path) == ("dynamic", "", "", ())
    assert explained == 0
    # `--list` gets the very same value, and why.
    listed = Evaluator(SymbolIndex(), "kotlin", explain=True).evaluate(tokens)
    assert listed == plain and listed.reason


def test_plain_check_evaluates_each_argument_straight_from_scan_and_explains_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each frame between ``scan`` and the evaluator is stack a deeply nested argument loses."""
    root = _repo(tmp_path, {"web/a.ts": 'analytics.track("Signed Up", { plan: tier });\n'})
    config = _config(
        root,
        """
        project: demo
        event_types:
          track: {preset: segment_track}
        """,
    )
    reads: list[tuple[bool, list[str]]] = []
    evaluate = Evaluator.evaluate

    def traced(self: Evaluator, tokens: Sequence[Token], *, field: str | None = None) -> Value:
        callers = [frame.function for frame in inspect.stack(0)[1:]]
        reads.append((self.explain, callers[: callers.index("scan")]))
        return evaluate(self, tokens, field=field)

    monkeypatch.setattr(Evaluator, "evaluate", traced)
    [item] = scan(config).items
    assert (item.name, item.properties) == ("Signed Up", {"plan": None})
    assert reads[0] == (False, ["_evaluate", "collect_call"])
    assert [explain for explain, _ in reads] == [False] * len(reads)


def _deepest_evaluation(config: CheckConfig) -> int:
    """The most frames ``scan`` stacks while it evaluates an argument, its own frame included.

    Every one counts toward Python's recursion limit, the ones below the
    innermost ``evaluate`` too, and the deepest is where a nested argument
    runs out of it. A first scan goes unwatched: what runs once in a process
    (``re`` compiling a pattern the first time it is used) is not counted.
    """
    scan(config)
    deepest = 0

    def profile(frame: FrameType, event: str, arg: object) -> None:
        nonlocal deepest
        if event != "call":
            return
        frames, evaluating = 1, False
        while frame.f_code.co_name != "scan" and frame.f_back is not None:
            evaluating = evaluating or frame.f_code.co_qualname == "Evaluator.evaluate"
            frames += 1
            frame = frame.f_back
        if evaluating:
            deepest = max(deepest, frames)

    previous = sys.getprofile()
    sys.setprofile(profile)
    try:
        scan(config)
    finally:
        sys.setprofile(previous)
    return deepest


@pytest.mark.parametrize(
    ("path", "source", "leaf", "frames"),
    [
        ("src/A.kt", "fun go() {\n    Tracker.log(ARGUMENT)\n}\n", "x", 48),
        ("src/A.kt", "fun go() {\n    Tracker.log(ARGUMENT)\n}\n", "a.b", 48),
        ("src/A.kt", "class A { fun go() {\n    Tracker.log(ARGUMENT)\n} }\n", "HOME", 48),
        # A format is filled in from its format string and arguments, which
        # are read one level down, as a concatenation reads its operands: its
        # `_format` and the format string's `evaluate` are two frames more.
        (
            "src/A.java",
            "class A { void go() {\n    Tracker.log(ARGUMENT);\n} }\n",
            'String.format("%s", y)',
            50,
        ),
    ],
)
def test_plain_check_stacks_no_more_frames_than_before_list(
    tmp_path: Path, path: str, source: str, leaf: str, frames: int
) -> None:
    """Plain ``tripl check`` reads an argument nested as deeply as it did before ``--list``.

    The recursion limit is left alone: a frame more at any level, or at the
    innermost value, is a level of nesting less.
    """
    argument = leaf
    for _ in range(20):
        argument = f'"a" + ({argument})'
    root = _repo(tmp_path, {path: source.replace("ARGUMENT", argument)})
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy: {calls: [{function: "Tracker.log", name_arg: 0}]}
        """,
    )
    # As on af5d1452, the last commit before `--list`, with Python 3.12, 3.13
    # and 3.14 alike: scan, map_call (now collect_call), _evaluate, evaluate,
    # then _concatenation and evaluate for each of the 20 levels, and the
    # innermost "a"'s _single, _string, template_text and its generator. No
    # other leaf goes deeper; the path's _reference, variable_name, re.sub and
    # re._compile go exactly as deep, and a constant's lookup in the type
    # around it no deeper.
    assert _deepest_evaluation(config) == frames


# --- target reasons ------------------------------------------------------------------
def _dynamic_reasons(found: Inventory) -> list[dict[str, str]]:
    return [dict(call.dynamic) for call in found.calls]


def test_a_dynamic_target_with_no_dynamic_value_says_why(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "web/a.ts": """
                analytics.track("Signed Up", "not a dictionary");
                analytics.track();
                trackStructEvent(props);
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          track: {preset: segment_track}
          se: {preset: snowplow_structured}
        """,
    )
    found = inventory(config)
    assert _dynamic_reasons(found) == [
        # Properties given as text: a value, of the wrong shape.
        {"properties": "wrong_shape"},
        # No argument, and an object argument that is not a literal: nothing passed.
        {"name": "not_passed"},
        {"name": "not_passed"},
    ]
    # The object argument is kept: it is why nothing was. At the top level of
    # a file no function explains it, so its reason is the evaluator's own.
    objects = [call.read.unread_object for call in found.calls]
    assert objects[:2] == [None, None]
    assert objects[2] is not None
    assert (objects[2].value.kind, objects[2].value.expression) == ("dynamic", "props")
    assert (objects[2].reason, objects[2].declared) == ("variable", None)


def test_every_dynamic_target_has_exactly_one_reason(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "Feature/Home.swift": SWIFT_FEATURE,
            "Tracking/AppEvents.swift": SWIFT_ENUMS,
            "web/src/checkout.ts": """
                analytics.track(eventName, props);
                analytics.track("Plan " + plan, { plan });
                trackStructEvent({ category: "checkout", action: verb });
                analytics.track(flag ? "A" : "B", "props");
                analytics.track();
            """,
        },
    )
    config = _config(
        root,
        WRAPPER_CONFIG.replace('sources: ["Feature/**"]', 'sources: ["Feature/**", "web/**"]')
        + "  track: {preset: segment_track}\n  st: {preset: snowplow_structured}\n",
    )
    found = inventory(config)
    dynamic: Counter[str] = Counter()
    reasons: dict[str, Counter[str]] = {}
    for call in found.calls:
        for target in call.items[0].dynamic:
            dynamic[target] += 1
        # The items key targets as --list does, so the two agree target for target.
        for target, code in call.dynamic.items():
            reasons.setdefault(target, Counter())[code] += 1
    assert dynamic, "the fixture has no dynamic target at all"
    assert {target: sum(codes.values()) for target, codes in reasons.items()} == dict(dynamic)
    assert all(code in REASON_CODES for codes in reasons.values() for code in codes)


def test_a_field_named_like_a_reserved_target_is_not_that_target(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Screens.kt": """
                fun showScreen(screenName: String) {
                    track("screen_view", screenName)
                }
                fun relay(event: String, screenName: String) {
                    track(event, screenName)
                }
                fun openBag(bag: Map<String, Any>) {
                    log("open", bag)
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          screen: {calls: [{function: "track", positional: [name, "field:name"]}]}
          bag: {calls: [{function: "log", positional: [name, "field:properties"]}]}
        """,
    )
    found = inventory(config)
    # Each its own reason: not the event name's wrong shape, nor properties not passed.
    assert _dynamic_reasons(found) == [
        {"field:name": "parameter"},
        {"name": "parameter", "field:name": "parameter"},
        {"field:properties": "parameter"},
    ]
    # The items plain check sends key them the same way: never the reserved target.
    assert [call.items[0].dynamic for call in found.calls] == [
        ("field:name",),
        ("name", "field:name"),
        ("field:properties",),
    ]
    assert summarize(found).targets == {
        "screen": {"name": 2, "field:name": 2},
        "bag": {"name": 1, "field:properties": 1},
    }
    assert [
        (forwarder.function, [parameter.targets for parameter in forwarder.parameters])
        for forwarder in found.forwarders
    ] == [
        ("openBag", [("field:properties",)]),
        ("relay", [("name",), ("field:name",)]),
        ("showScreen", [("field:name",)]),
    ]


@pytest.mark.parametrize(
    ("path", "source"),
    [
        (
            "app/Tracking.kt",
            """
            fun track(event: String, screen: String) {
                Analytics.log(event, screen)
            }
            fun open() {
                track("screen_view", "home")
            }
            """,
        ),
        (
            "app/Tracking.java",
            """
            class Tracking {
                void track(String event, String screen) throws IOException {
                    Analytics.log(event, screen);
                }
                void open() {
                    track("screen_view", "home");
                }
            }
            """,
        ),
        # An interface method with untyped parameters reads exactly like a call.
        (
            "web/tracking.ts",
            """
            export interface Tracker {
              track(event, screen);
            }
            export function open() {
              track("screen_view", "home");
            }
            """,
        ),
    ],
    ids=["kotlin", "java", "ts-interface"],
)
def test_a_function_declaration_is_not_sent_as_a_call(
    tmp_path: Path, path: str, source: str
) -> None:
    """``find_calls`` reads ``fun track(event: String, ...) {`` as a call to ``track``.

    The spec names ``track``, so plain check used to send the declaration as a
    tracking call whose name was the parameter ``event`` - a dynamic row, or
    under --strict a warning, for a line that tracks nothing.
    """
    root = _repo(tmp_path, {path: source})
    config = _config(
        root,
        """
        project: demo
        event_types:
          screen: {calls: [{function: "track", positional: [name, "field:screen"]}]}
        """,
    )

    items = scan(config).items

    assert [(item.name, dict(item.fields)) for item in items] == [
        ("screen_view", {"screen": "home"})
    ]
    # --list agrees: one call site, the real one.
    assert [call.items[0].name for call in inventory(config).calls] == ["screen_view"]


def test_jsx_text_that_says_interface_does_not_hide_a_call(tmp_path: Path) -> None:
    """UI copy with the word ``interface`` before a ``{…}`` child is no interface.

    Read as one, the call that starts the child would be a method declaration,
    and plain check would drop it without a word.
    """
    root = _repo(
        tmp_path,
        {
            "web/Banner.tsx": """
            export function Banner() {
              return <p>Our new interface is ready, {track("banner_seen", "home")}</p>;
            }
            """
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          screen: {calls: [{function: "track", positional: [name, "field:screen"]}]}
        """,
    )

    items = scan(config).items

    assert [(item.name, dict(item.fields)) for item in items] == [
        ("banner_seen", {"screen": "home"})
    ]


# --- function scopes -----------------------------------------------------------------
def _scope_at(language: str, source: str, marker: str = "log") -> FunctionScope | None:
    """The innermost function scope around the first ``marker(`` call in ``source``."""
    source = textwrap.dedent(source)
    tokens = tokenize(source, language)
    index = next(
        position
        for position, token in enumerate(tokens)
        if token.text == marker and tokens[position + 1].is_punct("(")
    )
    return ScopeIndex(tokens, language, source).innermost(index)


def test_a_jsx_closing_tag_in_attribute_braces_does_not_keep_the_function_open() -> None:
    # `</div>` once lexed as a regex running to the end of the line, taking the
    # `}` that closes the attribute with it, so the function never closed and
    # every call after it was read as inside it.
    source = """
        function App(page) {
          const el = <Route element={<div>Home</div>} />
          return el
        }
        log(page)
        """
    assert _scope_at("ts", source) is None
    tokens = tokenize(textwrap.dedent(source), "ts")
    assert "/regex/" not in [token.text for token in tokens]


@pytest.mark.parametrize(
    ("language", "source", "name", "parameters"),
    [
        ("kotlin", "fun track(event: String) {\n    log(event)\n}\n", "track", ["event"]),
        ("kotlin", "fun track(event: String) = log(event)\n", "track", ["event"]),
        # An expression body may start on the line after `=`.
        ("kotlin", "fun track(event: String): Unit =\n    log(event)\n", "track", ["event"]),
        (
            "kotlin",
            "fun <T> Analytics.track(event: T, params: Map<String, Any> = emptyMap()) {\n"
            "    log(event)\n}\n",
            "track",
            ["event", "params"],
        ),
        (
            "swift",
            "func track(_ event: String) async throws -> Bool {\n    log(event)\n}\n",
            "track",
            ["event"],
        ),
        ("swift", "init(event: String) {\n    log(event)\n}\n", "init", ["event"]),
        ("swift", "public init?(event: String) {\n    log(event)\n}\n", "init", ["event"]),
        (
            "java",
            "public void track(String event) throws IOException, IllegalStateException {\n"
            "    log(event);\n}\n",
            "track",
            ["event"],
        ),
        ("ts", "function track(event: string) {\n  log(event);\n}\n", "track", ["event"]),
        (
            "ts",
            "class A {\n  async track(event: string): Promise<void> {\n    log(event);\n  }\n}\n",
            "track",
            ["event"],
        ),
        # A TypeScript return type may hold an object type, a function type or `object`.
        (
            "ts",
            "export async function logPurchase(productId: string): Promise<{ ok: boolean }> {\n"
            "  await log(productId)\n}\n",
            "logPurchase",
            ["productId"],
        ),
        (
            "ts",
            "function register(event) {\n  return {\n    send(event: string): { sent: boolean } {\n"
            "      log(event)\n    },\n  }\n}\n",
            "send",
            ["event"],
        ),
        (
            "ts",
            "function trackScreen(screen: string): () => void {\n"
            "  log(screen)\n  return () => {}\n}\n",
            "trackScreen",
            ["screen"],
        ),
        (
            "ts",
            "function payload(event: string): object {\n  log(event)\n}\n",
            "payload",
            ["event"],
        ),
        (
            "ts",
            "function payload(event: string): Record<string, object> {\n  log(event)\n}\n",
            "payload",
            ["event"],
        ),
        (
            "ts",
            "function pick<T>(value: T): T extends { id: string } ? string : never {\n"
            "  log(value)\n}\n",
            "pick",
            ["value"],
        ),
        (
            "ts",
            "const isEvent = (value: unknown): value is { name: string } => {\n"
            "  log(value)\n  return true\n}\n",
            "isEvent",
            ["value"],
        ),
        # An object type, or a function type's parameters, of any length: a part
        # in brackets counts as one token of a return type.
        (
            "ts",
            "export async function load(screen: string): Promise<{ "
            + "; ".join(f"field{number}: string | null" for number in range(12))
            + " }> {\n  log(screen)\n}\n",
            "load",
            ["screen"],
        ),
        (
            "ts",
            "const load = async (screen: string): Promise<{ "
            + "; ".join(f"field{number}: string | null" for number in range(12))
            + " }> => {\n  log(screen)\n}\n",
            "load",
            ["screen"],
        ),
        (
            "kotlin",
            "fun handler(screen: String): ("
            + ", ".join(["Map<String, Any>"] * 8)
            + ") -> Unit {\n    log(screen)\n}\n",
            "handler",
            ["screen"],
        ),
        ("ts", "const track = (event: string) => {\n  log(event);\n};\n", "track", ["event"]),
        ("ts", "const track = async (event: string) => log(event);\n", "track", ["event"]),
        ("ts", "const track = event => log(event);\n", "track", ["event"]),
        ("objc", "static void track(NSString *event) {\n    log(event);\n}\n", "track", ["event"]),
    ],
)
def test_function_scopes_per_shape(
    language: str, source: str, name: str, parameters: list[str]
) -> None:
    scope = _scope_at(language, source)
    assert scope is not None
    assert (scope.name, [parameter.name for parameter in scope.parameters]) == (name, parameters)


@pytest.mark.parametrize(
    ("language", "source"),
    [
        # A lambda, a closure, a control-flow block and an anonymous function are no scopes.
        ("kotlin", "items.forEach { event -> log(event) }\n"),
        ("kotlin", "init {\n    log(event)\n}\n"),
        ("kotlin", "constructor(event: String) : this() {\n    log(event)\n}\n"),
        ("swift", "items.forEach { event in log(event) }\n"),
        ("ts", "if (ready) {\n  log(event);\n}\n"),
        ("java", "while (ready) {\n    log(event);\n}\n"),
        ("ts", "items.forEach(function (event) {\n  log(event);\n});\n"),
        # Objective-C methods split their parameters between selector parts.
        ("objc", "- (void)track:(NSString *)event {\n    log(event);\n}\n"),
        # A call at the end of a line is no method of the block that follows it.
        ("ts", "send(event)\nif (ready) {\n  log(event);\n}\n"),
        # A signature tail is short, a part in brackets counting as one token: a
        # run of them is no return type, and no body is found past it. What a
        # `<…>` holds counts token by token, so no tail runs on through nested
        # type arguments.
        ("ts", "function track(event: string): " + "(e) " * 40 + "{\n  log(event);\n}\n"),
        ("ts", "const track = (event: string): " + "(e) " * 40 + "=> {\n  log(event);\n}\n"),
        (
            "ts",
            "const track = (event: string): Promise<" + "E " * 40 + "> => {\n  log(event);\n}\n",
        ),
    ],
)
def test_what_is_no_function_scope(language: str, source: str) -> None:
    assert _scope_at(language, source) is None


@pytest.mark.parametrize(
    ("language", "source", "name", "parameters"),
    [
        ("kotlin", "abstract fun a(event: String)\nfun b() { log(event) }\n", "b", []),
        # TypeScript with no `;`: a `void` return type is no `void` operator, and
        # a name with a parameter list after it starts the next member.
        (
            "ts",
            "abstract class A {\n  abstract a(event: string): void\n  b() { log(event) }\n}\n",
            "b",
            [],
        ),
        (
            "ts",
            "class A {\n  send(event: string): void\n  send(event: string, props: object): void\n"
            "  send(event: string, props?: object) {\n    log(event)\n  }\n}\n",
            "send",
            ["event", "props"],
        ),
    ],
)
def test_a_body_less_function_does_not_claim_the_next_body(
    language: str, source: str, name: str, parameters: list[str]
) -> None:
    scope = _scope_at(language, source)
    assert scope is not None
    assert (scope.name, [parameter.name for parameter in scope.parameters]) == (name, parameters)


@pytest.mark.parametrize(
    ("language", "source", "name"),
    [
        # A call on the line after an expression body is not in it ...
        ("kotlin", 'fun label(event: String) = "x_$event"\nval opened = log(event)\n', None),
        (
            "ts",
            "const relay = (event: string) => send(event)\n"
            'window.addEventListener("message", (event) => log(event.data))\n',
            None,
        ),
        # ... nor one past a comma at the arrow's own level.
        ("ts", "const relay = (event: string) => send(event), opened = log(event)\n", None),
        # A line that starts with `.`, `?.`, `?:`, `&&` or `||` goes on with it,
        # and so does the line after one that ends in an operator.
        ("kotlin", "fun label(event: String) = builder\n    .also { log(event) }\n", "label"),
        ("kotlin", "fun label(event: String) = builder\n    ?.also { log(event) }\n", "label"),
        ("ts", "const label = (event: string) => builder\n  ?.also(() => log(event))\n", "label"),
        ("kotlin", "fun pick(event: String?) = event\n    ?: log(event)\n", "pick"),
        ("kotlin", "fun logAnd(event: String) = enabled\n    && log(event)\n", "logAnd"),
        ("kotlin", "fun logOr(event: String) = disabled\n    || log(event)\n", "logOr"),
        ("ts", "const logAnd = (event: string) => enabled\n  && log(event)\n", "logAnd"),
        ("ts", "const logOr = (event: string) => disabled\n  || log(event)\n", "logOr"),
        ("kotlin", "fun logAnd(event: String) = enabled &&\n  log(event)\n", "logAnd"),
        # A brace-less Kotlin `if (…)` takes its branch from the next line, and
        # `else`, `catch` and `finally` go on; a TypeScript ternary may take a
        # line per branch.
        (
            "kotlin",
            "fun logIf(event: String, on: Boolean) =\n  if (on)\n    log(event)\n  else Unit\n",
            "logIf",
        ),
        (
            "kotlin",
            "fun pick(event: String, on: Boolean) = if (on) Unit\n    else log(event)\n",
            "pick",
        ),
        (
            "kotlin",
            "fun safe(event: String) = try { parse(event) }\n"
            "    catch (e: Exception) { log(event) }\n",
            "safe",
        ),
        (
            "kotlin",
            "fun safe(event: String) = try { parse(event) }\n    finally { log(event) }\n",
            "safe",
        ),
        (
            "ts",
            "export const logTap = (tap: string) =>\n  enabled\n    ? log(tap)\n    : undefined;\n",
            "logTap",
        ),
        # A line that starts with `+` goes on in TypeScript, and is a statement of
        # its own in Kotlin.
        ("ts", 'const label = (event: string) => "x_" + event\n  + log(event)\n', "label"),
        (
            "kotlin",
            'fun outer(event: String) {\n    fun label(event: String) = "x_$event"\n'
            "    +log(event)\n}\n",
            "outer",
        ),
    ],
)
def test_where_an_expression_body_ends(language: str, source: str, name: str | None) -> None:
    scope = _scope_at(language, source)
    assert (None if scope is None else scope.name) == name


def _bodiless(language: str, source: str) -> list[str]:
    """Each declaration with no body in ``source``: its line, up to its parameter list's end."""
    source = textwrap.dedent(source)
    scopes = ScopeIndex(tokenize(source, language), language, source)
    return [source[:end].rpartition("\n")[2].strip() for end in sorted(scopes.bodiless)]


@pytest.mark.parametrize(
    ("language", "source", "declarations"),
    [
        (
            "kotlin",
            """
            interface Tracker {
                fun <T : Any> trackEvent(event: T, props: Map<String, Any>)
                fun logScreen(screen: String): Unit
            }
            abstract class Base {
                abstract fun send(name: String)
            }
            fun relay(event: String) {
                trackEvent(event, props)
                return f(x)
                x = f(y)
                F(x)
                this.track(e)
            }
            """,
            [
                "fun <T : Any> trackEvent(event: T, props: Map<String, Any>)",
                "fun logScreen(screen: String)",
                "abstract fun send(name: String)",
            ],
        ),
        (
            "swift",
            """
            protocol Tracking {
                func track(_ event: String) async throws -> Bool
                init(screen: String)
                init?(coder: NSCoder)
            }
            func relay(event: String) {
                trackEvent(event)
                return f(x)
                x = f(y)
                _ = F(x)
                self.track(e)
                super.init(nibName: nil, bundle: nil)
            }
            """,
            ["func track(_ event: String)", "init(screen: String)", "init?(coder: NSCoder)"],
        ),
        (
            "java",
            """
            public interface AnalyticsTracker {
                void trackEvent(String name, Map<String, Object> props);
                List<String> names() throws IOException;
                String[] keys();
            }
            public abstract class Base {
                public abstract void logEvent(String name, Bundle params);
                public native int count(int x);
                void relay(String event) {
                    trackEvent(name);
                    return f(x);
                    x = f(y);
                    new F(x);
                    this.track(e);
                    assert valid(x);
                    Collections.<String>emptyList();
                    return count > limit(x);
                }
            }
            """,
            [
                "void trackEvent(String name, Map<String, Object> props)",
                "List<String> names()",
                "String[] keys()",
                "public abstract void logEvent(String name, Bundle params)",
                "public native int count(int x)",
            ],
        ),
        (
            "objc",
            """
            #import <Foundation/Foundation.h>

            void TrackEvent(NSString *name, NSDictionary *props);
            NSString *EventName(NSInteger code) NS_SWIFT_NAME(eventName(code:));
            FOUNDATION_EXPORT NSArray<NSString *> *EventNames(void);

            static void Relay(NSString *event) {
                TrackEvent(event, nil);
                return f(x);
                x = f(y);
                y = a * f(x);
                self.track(e);
            }
            """,
            [
                "void TrackEvent(NSString *name, NSDictionary *props)",
                "NSString *EventName(NSInteger code)",
                "FOUNDATION_EXPORT NSArray<NSString *> *EventNames(void)",
            ],
        ),
        # A prototype a `#define` holds, on its line or the next one a `\`
        # continues it to, is still a declaration, as is one whose return type
        # has a line of its own.
        (
            "objc",
            """
            #define DECLARE_SCREEN void TrackScreen(NSString *name);
            #define DECLARE_LOG(name) \\
                void name(NSString *event);
            #if DEBUG
            NSString *
            DebugName(NSInteger code);
            #endif
            """,
            [
                "#define DECLARE_SCREEN void TrackScreen(NSString *name)",
                "void name(NSString *event)",
                "DebugName(NSInteger code)",
            ],
        ),
        (
            "ts",
            """
            export interface Tracker {
              trackEvent(name: string, props: object);
              trackPage(page: string): void;
              flush(): void
            }
            abstract class Base {
              abstract send(event: string): void
              protected abstract name()
              log(event: string): void
              log(event: string, props: object): void
              log(event: string, props?: object) {}
            }
            declare function track(event: string): void;
            export function format(event: string): string
            export function format(event: string, id?: number) { return event }
            function relay(event: string) {
              trackEvent(name);
              return f(x);
              x = f(y);
              new F(x);
              this.track(e)
              cond ? track(a) : skip(b)
              const value = cond ? -track(a) : b
              const remove = async (id: string) => drop(id)
            }
            """,
            [
                "trackEvent(name: string, props: object)",
                "trackPage(page: string)",
                "flush()",
                "abstract send(event: string)",
                "protected abstract name()",
                "log(event: string)",
                "log(event: string, props: object)",
                "declare function track(event: string)",
                "export function format(event: string)",
            ],
        ),
        # An interface holds no calls, so a method in its body declares with
        # no type, modifier or `;`. Its `{` closing ends that: a call after
        # the interface, or in an object type, is still not a declaration.
        (
            "ts",
            """
            export interface Tracker<T extends { id: string }> extends Base<T>, Other {
              trackEvent(name, props);
              flush()
              send<E>(event)
              log?(event);
              delete(key)
              options: {
                emit(name);
              };
              handler: (name) => void;
            }
            declare global {
              interface Window {
                trackPage(page);
              }
            }
            type Api = { emit(name); };
            const tracker = { send(name) { trackEvent(name); } };
            function relay(event: string) {
              trackEvent(name, props);
              config.interface(name)
            }
            """,
            [
                "trackEvent(name, props)",
                "flush()",
                "send<E>(event)",
                "log?(event)",
                "delete(key)",
                "trackPage(page)",
            ],
        ),
        # A header of any length still opens an interface body, and an untyped
        # construct signature declares there too. The word `interface` in JSX
        # text starts no declaration, so the call in the `{…}` after it stays a
        # call, whatever follows the word.
        (
            "ts",
            "export interface Wide extends "
            + ", ".join(f"Base{number}<T>" for number in range(40))
            + """ {
              track(name, props);
              new(config);
            }
            export function Banner() {
              return <p>Our new interface is ready, {track("banner_seen", "home")}</p>;
            }
            export function Reset() {
              return <p>Reset interface layout {logEvent("reset_shown")}</p>;
            }
            """,
            ["track(name, props)", "new(config)"],
        ),
    ],
)
def test_declarations_with_no_body_are_kept_and_calls_are_not(
    language: str, source: str, declarations: list[str]
) -> None:
    # Each is where its parameter list ends, as `find_calls` reports a call's end.
    assert _bodiless(language, source) == declarations


@pytest.mark.parametrize(
    "directive",
    [
        "#endif",
        "#else",
        "#if DEBUG",
        "#ifdef ANALYTICS_ENABLED",
        "#elif LEGACY",
        "#pragma clang diagnostic pop",
        "#import <Foundation/Foundation.h>",
        # A line that ends in a `\` goes on with the next one.
        "#define TRACKING_ENABLED \\\n    YES",
    ],
)
def test_a_preprocessor_line_ends_in_no_return_type(directive: str) -> None:
    source = (
        f"{directive}\nvoid TrackEvent(NSString *name);\n"
        f"{directive}\nNSString *EventName(NSInteger code);\n"
        f"{directive}\nNSArray<NSString *> *EventNames(void);\n"
        f"static void Relay(NSString *event) {{\n{directive}\n    TrackShown(event, nil);\n}}\n"
    )
    # Nor in a modifier: a prototype on the line after one is still a
    # declaration, whatever its return type, and a call is a call.
    assert _bodiless("objc", source) == [
        "void TrackEvent(NSString *name)",
        "NSString *EventName(NSInteger code)",
        "NSArray<NSString *> *EventNames(void)",
    ]


class _Read(str):
    """A source that counts the characters its slices and searches pass over."""

    read = 0

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        part = super().__getitem__(key)
        self.read += len(part)
        return part

    def find(
        self, sub: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None
    ) -> int:
        found = super().find(sub, start, end)
        low, high, _ = slice(start, end).indices(len(self))
        self.read += (found + len(sub) if found >= 0 else high) - low
        return found

    def rfind(
        self, sub: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None
    ) -> int:
        found = super().rfind(sub, start, end)
        low, high, _ = slice(start, end).indices(len(self))
        self.read += high - (found if found >= 0 else low)
        return found


def _macro_read(lines: int) -> int:
    """How much of a ``#define`` of ``lines`` continued prototypes ``ScopeIndex`` reads."""
    prototypes = "".join(f"    NSString *Name{number}(int code); \\\n" for number in range(lines))
    text = f"#define DECLARE_ALL \\\n{prototypes}    NSString *NameLast(int code)\n"
    source = _Read(text)
    assert len(ScopeIndex(tokenize(text, "objc"), "objc", source).bodiless) == lines
    return source.read


def test_a_long_macro_is_not_read_again_for_each_line_it_continues() -> None:
    """Each prototype a ``\\``-continued ``#define`` holds is on the directive's line."""
    # Walking back to the `#define` from each of its lines would read the
    # macro once per line: twice the lines, four times the reading.
    assert _macro_read(400) < 3 * _macro_read(200)


@pytest.mark.parametrize(
    ("language", "source"),
    [
        ("ts", "f(a, [b, {c: d}], g(h()))"),
        ("kotlin", "fun f(a: (Int) -> Unit = { x -> g(x) }) { h[0] }"),
        ("java", "int f(int[] a) { return g(a[0]); }"),
        # Never closed, closed twice, closed by the other kind.
        ("ts", "f(a, (b, [c"),
        ("ts", ") ] f(a)) } g("),
        ("swift", "f(a: [b) ] { c ) }"),
        ("objc", "( ] [ ) { ( } )"),
        ("ts", ""),
    ],
)
def test_the_bracket_table_closes_each_bracket_where_matching_does(
    language: str, source: str
) -> None:
    tokens = tokenize(source, language)
    table = closers(tokens)
    assert len(table) == len(tokens)
    for index, token in enumerate(tokens):
        if token.is_punct("(", "[", "{"):
            assert table[index] == matching(tokens, index), (index, token.text)


class _Counted(list[Token]):
    """A token list that counts the tokens its reads pass over: one per index, a slice's length."""

    read = 0

    @overload
    def __getitem__(self, key: SupportsIndex) -> Token: ...

    @overload
    def __getitem__(self, key: slice) -> list[Token]: ...

    def __getitem__(self, key: SupportsIndex | slice) -> Token | list[Token]:
        part = super().__getitem__(key)
        self.read += len(part) if isinstance(part, list) else 1
        return part


def _nest_read(language: str, nest: str, inside: str, close: str, depth: int) -> int:
    """How many tokens ``ScopeIndex`` reads on ``nest`` written ``depth`` times inside itself."""
    text = nest * depth + inside + close * depth
    tokens = _Counted(tokenize(text, language))
    ScopeIndex(tokens, language, text)
    return tokens.read


@pytest.mark.parametrize(
    ("language", "nest", "inside", "close"),
    [
        # Calls, which a TypeScript method's shape reads as declarations to rule out.
        ("ts", "f(", "x", ")"),
        ("ts", "f({a: ", "1", "})"),
        # Declarations with no body, each in the last one's parameter list.
        ("java", "int f(", "x", ")"),
        ("objc", "int f(", "x", ")"),
        ("kotlin", "fun f(", "", ")"),
        ("swift", "func f(", "", ")"),
        ("ts", "const a = async (a): (", "x", ")"),
        # Declarations with a body, each in the last one's default value.
        ("ts", "function f(a = ", "1", ") {}"),
        ("ts", "function f({ a = ", "1", " }) {}"),
        ("kotlin", "fun f(a: Int = ", "1", ") {}"),
        ("swift", "func f(a: Int = ", "1", ") {}"),
        # Declarations with an expression body, each in the last one's body.
        ("ts", "const a = (x) => g(() => { ", "h(x)", " })"),
        ("ts", "const a = x => g(", "1", ")"),
        ("ts", "const a = (x): T => g(", "1", ")"),
        ("kotlin", "fun f() = run { ", "1", " }"),
        ("kotlin", "fun f(): Int = g(", "1", ")"),
    ],
)
def test_brackets_nested_deep_are_not_read_again_at_each_level(
    language: str, nest: str, inside: str, close: str
) -> None:
    # Looking for each level's closing bracket from its opening one, or
    # reading each level's parameter list whole, reads all the levels inside
    # it again: twice the depth, four times the reading.
    shallow = _nest_read(language, nest, inside, close, 500)
    assert _nest_read(language, nest, inside, close, 1000) < 3 * shallow


class _Watched(Token):
    """A token that counts each look at what it holds (its kind, its text, ...).

    Copying a token into an argument does not look at it; reading it to find
    where a call closes or where an argument ends does.
    """

    __slots__ = ()
    looks = 0

    def __getattribute__(self, name: str) -> Any:
        if not name.startswith("__"):
            _Watched.looks += 1
        return super().__getattribute__(name)


def _calls_read(language: str, nest: str, inside: str, close: str, depth: int) -> int:
    """How many times ``find_calls`` looks at a token in ``nest`` written ``depth`` deep.

    The arguments it hands out are copies of their tokens, so a nest hands out
    the square of its depth in tokens whatever the reading; those copies do not
    look at the tokens and are not counted.
    """
    text = nest * depth + inside + close * depth
    tokens: list[Token] = [
        _Watched(token.kind, token.text, token.offset, token.end, token.parts, token.at)
        for token in tokenize(text, language)
    ]
    _Watched.looks = 0
    assert len(find_calls(tokens, language, text)) >= depth
    return _Watched.looks


@pytest.mark.parametrize(
    ("language", "nest", "inside", "close"),
    [
        ("kotlin", "f(", "x", ")"),
        ("kotlin", "f(a = ", "1", ")"),
        ("swift", "f(a: ", "1", ")"),
        ("java", "f(1, ", "x", ")"),
        ("ts", "f([", "x", "])"),
        # A builder chain after each call, and a chain that leads to one.
        ("ts", "f(g(x).h(", "1", "))"),
        ("ts", "f(", "x", ").g(1)"),
        # Message sends, the value of a part and the receiver.
        ("objc", "[x a:", "1", "]"),
        ("objc", "[x a:1, ", "1", "]"),
        ("objc", "[", "[x a:1]", " b:1]"),
    ],
)
def test_calls_nested_deep_are_not_read_again_at_each_level(
    language: str, nest: str, inside: str, close: str
) -> None:
    # Looking for each call's closing bracket from its opening one, or
    # splitting each argument list token by token, reads all the calls inside
    # it again: twice the depth, four times the reading.
    shallow = _calls_read(language, nest, inside, close, 500)
    assert _calls_read(language, nest, inside, close, 1000) < 3 * shallow


@pytest.mark.parametrize(
    ("language", "source", "read"),
    [
        (
            "kotlin",
            "f(g(a, h(b, c)), d = k(e))",
            [("f", "g(a,h(b,c)) | d:k(e)"), ("g", "a | h(b,c)"), ("h", "b | c"), ("k", "e")],
        ),
        # Never closed: each call's arguments run to the end.
        ("ts", "f(a, g(b, [c", [("f", "a | g(b,[c"), ("g", "b | [c")]),
        # A trailing comma leaves an empty last argument, as before.
        ("swift", "f(a: 1, g(b),)", [("f", "a:1 | g(b) | "), ("g", "b")]),
        (
            "objc",
            "[[Log shared] send:[x name:@[a, b], 2] extra:f(c, d), e]",
            [
                ("[Log shared]", "send:[xname:@[a,b],2] | extra:f(c,d)"),
                ("f", "c | d"),
                ("x", "name:@[a,b]"),
            ],
        ),
    ],
)
def test_nested_calls_keep_their_whole_arguments(
    language: str, source: str, read: list[tuple[str, str]]
) -> None:
    def written(arg: Arg) -> str:
        value = "".join(token.text for token in arg.tokens)
        return f"{arg.label}:{value}" if arg.label else value

    calls = find_calls(tokenize(source, language), language, source)
    assert sorted(
        (call.callee, " | ".join(written(arg) for arg in call.args)) for call in calls
    ) == sorted(read)


def test_a_typescript_parameter_list_tells_a_declaration_from_a_call() -> None:
    # With no body, no return type and no modifier, only the parameters say
    # this is a member's declaration: a type, a `?`, or a destructured
    # parameter's type, past decorators and modifiers. An argument has none.
    source = """
        class Base {
          optional(event?);
          rest(...names: string[]);
          decorated(@Inject() readonly service: Service);
          destructured({ a, b }: Props);
          listed([first, second]: string[]);
          generic(map: Map<string, number>, other);
          nested({ a: { b } }: Deep);
          maybe(count?: number);
          f(a, b);
          f({ a: g({ b: 1 }) });
          f([a, b]);
          f(a ? b : c);
          f(...rest);
        }
        """
    assert _bodiless("ts", source) == [
        "optional(event?)",
        "rest(...names: string[])",
        "decorated(@Inject() readonly service: Service)",
        "destructured({ a, b }: Props)",
        "listed([first, second]: string[])",
        "generic(map: Map<string, number>, other)",
        "nested({ a: { b } }: Deep)",
        "maybe(count?: number)",
    ]


@pytest.mark.parametrize(
    ("language", "source", "names"),
    [
        (
            "kotlin",
            "fun f(a: Int = g(1, 2), b: (Int) -> Unit = { x -> h(x) }, vararg c: String) {}",
            [("a", 0, "a"), ("b", 1, "b"), ("c", 2, "c")],
        ),
        (
            "swift",
            "func f(_ a: Int = g(x: 1), label b: [String: Int] = [:], c: (Int) -> Void) {}",
            [("a", 0, None), ("b", 1, "label"), ("c", 2, "c")],
        ),
        (
            "ts",
            "function f({ a, b }: Props, c = { d: [1, 2] }, @Inject() e?: E, ...rest: R[]) {}",
            [("c", 1, None), ("e", 2, None), ("rest", 3, None)],
        ),
        (
            "java",
            'void f(@Named("x") final Map<String, List<Integer>> a, int[] b, String... c) {}',
            [("a", 0, None), ("b", 1, None), ("c", 2, None)],
        ),
    ],
)
def test_a_parameter_is_named_by_what_stands_before_its_default(
    language: str, source: str, names: list[tuple[str, int, str | None]]
) -> None:
    (scope,) = ScopeIndex(tokenize(source, language), language, source).functions
    assert [(found.name, found.index, found.label) for found in scope.parameters] == names


@pytest.mark.parametrize("language", ["java", "objc"])
def test_any_number_of_type_parameter_lists_is_read_back(language: str) -> None:
    # More `<…>` lists before a declaration than Python's stack is deep.
    lists = "<A>" * 2000
    source = f"class A {{\n    {lists} List<T> f();\n    void go() {{ log(x); }}\n}}\n"
    assert _bodiless(language, source) == [f"{lists} List<T> f()"]
    scope = _scope_at(language, source)
    assert scope is not None and scope.name == "go"


@pytest.mark.parametrize(
    ("language", "source", "owner"),
    [
        (
            "swift",
            "struct ScreenView<T>: View, Equatable where T: Hashable {\n"
            "    init(screen: String) {\n        log(screen)\n    }\n}\n",
            "ScreenView",
        ),
        (
            "swift",
            "final class Home: UIViewController {\n"
            "    override init() {\n        log(x)\n    }\n}\n",
            "Home",
        ),
        # An extension's type is the last part of its dotted name.
        (
            "swift",
            "extension Analytics.Screen: CustomStringConvertible {\n"
            "    public init(name: String) {\n        log(name)\n    }\n}\n",
            "Screen",
        ),
        ("swift", "init(event: String) {\n    log(event)\n}\n", None),
        (
            "ts",
            "export class PageView<T extends { id: string }> extends Base<T> implements Tracked {\n"
            "  constructor(page: string) {\n    log(page)\n  }\n}\n",
            "PageView",
        ),
        (
            "ts",
            "const PageView = class extends Base {\n  constructor(page: string) {\n"
            "    log(page)\n  }\n}\n",
            None,
        ),
        # Only an `init` or a `constructor` is called by its type's name.
        ("ts", "class PageView {\n  track(page: string) {\n    log(page)\n  }\n}\n", None),
    ],
)
def test_an_initializer_belongs_to_the_type_around_it(
    language: str, source: str, owner: str | None
) -> None:
    scope = _scope_at(language, source)
    assert scope is not None and scope.owner == owner


@pytest.mark.parametrize(
    ("header", "owner"),
    [
        # In TypeScript `object` is a type, not a Kotlin declaration ...
        ("export class Store<T extends object>", "Store"),
        ("export class Cache extends Map<string, object>", "Cache"),
        ("class Relay implements Handler<object>", "Relay"),
        ("class Pair<K, V = object>", "Pair"),
        ("abstract class Shape<T extends object = {}>", "Shape"),
        # ... and `internal` a name, not a Kotlin modifier.
        ("class Home extends internal.Screen", "Home"),
        # In `<…>` a TypeScript keyword may be part of a type.
        ("class Tuple<const T extends readonly string[]>", "Tuple"),
        ("class Factory<T extends new () => View>", "Factory"),
    ],
)
def test_a_typescript_class_header_holds_typescript_s_words(header: str, owner: str) -> None:
    scope = _scope_at(
        "ts", f"{header} {{\n  constructor(page: string) {{\n    log(page)\n  }}\n}}\n"
    )
    assert scope is not None and scope.owner == owner


def test_the_scope_index_finds_the_innermost_body_and_the_last_local_before_a_call() -> None:
    source = textwrap.dedent(
        """
        fun outer(event: String) {
            val name = "a"
            fun first() { log(name) }
            fun second() {
                val name = "b"
                log(name)
                val late = "c"
            }
            log(event)
        }
        """
    )
    tokens = tokenize(source, "kotlin")
    scopes = ScopeIndex(tokens, "kotlin", source)
    calls = [index for index, token in enumerate(tokens) if token.text == "log"]
    found: list[tuple[str, int | None]] = []
    for at in calls:
        scope = scopes.innermost(at)
        assert scope is not None
        local = scopes.local_declaration(scope, at, tokens[at + 2].text)
        line = None if local is None else source.count("\n", 0, tokens[local].offset) + 1
        found.append((scope.name, line))
    # The local of `outer` is not in `first`'s body; after `second`, the walk
    # goes out past both siblings to `outer`.
    assert found == [("first", None), ("second", 6), ("outer", None)]
    assert scopes.local_declaration(scopes.functions[2], calls[1], "late") is None


def test_parameters_carry_their_position_and_the_label_a_caller_writes() -> None:
    swift = _scope_at(
        "swift",
        'func track(_ event: String, for kind: Kind, label: String = "x") {\n    log(event)\n}\n',
    )
    assert swift is not None
    assert [(p.name, p.index, p.label) for p in swift.parameters] == [
        ("event", 0, None),
        ("kind", 1, "for"),
        ("label", 2, "label"),
    ]
    kotlin = _scope_at(
        "kotlin",
        "fun track(@Tag vararg events: String, crossinline done: () -> Unit,) {\n"
        "    log(events)\n}\n",
    )
    assert kotlin is not None
    assert [(p.name, p.index, p.label) for p in kotlin.parameters] == [
        ("events", 0, "events"),
        ("done", 1, "done"),
    ]
    ts = _scope_at("ts", "function track({ a }: P, name?: string, ...rest: R[]) {\n  log(a);\n}\n")
    assert ts is not None
    # A destructured part has no name but keeps its position.
    assert [(p.name, p.index, p.label) for p in ts.parameters] == [
        ("name", 1, None),
        ("rest", 2, None),
    ]


# --- what the listing reads, per call ------------------------------------------------
LOG_EVENT_CONFIG = """
project: demo
event_types:
  event:
    calls: [{function: "analytics.logEvent", positional: [name, properties]}]
"""


def _reads(call: ListedCall) -> dict[str, tuple[str, str | None, int | None]]:
    """``target -> (reason, function, line)`` for each value the call did not read."""
    return {
        target: (
            read.reason,
            read.declared.function if read.declared else None,
            read.declared.line if read.declared else None,
        )
        for target, read in call.read.targets()
        if read.value.kind == "dynamic"
    }


def test_a_variable_is_refined_from_the_function_the_call_sits_in(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Screen.kt": """
                class Screen {
                    fun logEvent(event: String, params: Bundle) {
                        analytics.logEvent(event, params)
                    }
                    fun onAction(action: UiAction) {
                        analytics.logEvent(action.event)
                    }
                    fun refresh(flag: Boolean) {
                        val log = if (flag) Events.A else Events.B
                        analytics.logEvent(log)
                    }
                    fun setup() {
                        items.forEach { event -> analytics.logEvent(event) }
                    }
                }
            """,
            "app/Nested.kt": """
                fun outer(event: String) {
                    fun inner() {
                        analytics.logEvent(event)
                    }
                    fun other() {
                        val event = compute()
                        analytics.logEvent(event)
                    }
                }
                abstract class Base {
                    abstract fun a(event: String)
                    fun b() { analytics.logEvent(event) }
                }
            """,
        },
    )
    found = inventory(_config(root, LOG_EVENT_CONFIG))
    assert [_reads(call) for call in found.calls] == [
        # app/Nested.kt: an outer function's parameter captured by an inner one
        # stays a variable; a local of the innermost function is a local.
        {"name": ("variable", None, None)},
        {"name": ("local", "other", 6)},
        # A body-less abstract function does not reach into the next body.
        {"name": ("variable", None, None)},
        # app/Screen.kt
        {"name": ("parameter", "logEvent", 2), "properties": ("parameter", "logEvent", 2)},
        {"name": ("parameter_property", "onAction", 5)},
        {"name": ("local", "refresh", 9)},
        # A lambda's own parameter: lambdas are no scopes.
        {"name": ("variable", None, None)},
    ]
    forwarder = found.calls[3].read.name
    assert forwarder is not None and forwarder.declared is not None
    parameter = forwarder.declared.parameter
    assert parameter is not None and (parameter.name, parameter.index, parameter.label) == (
        "event",
        0,
        "event",
    )
    # Only a bare parameter makes a forwarder: `action.event` is set where the
    # action is built, so `onAction` is none.
    assert [forwarder.function for forwarder in found.forwarders] == ["logEvent"]


def test_swift_guard_let_keeps_a_parameter_a_parameter(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Track.swift": """
                func track(event: String?) {
                    guard let event = event else { return }
                    Analytics.shared.logEvent(event)
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          legacy: {calls: [{function: "Analytics.shared.logEvent", name_arg: 0}]}
        """,
    )
    [call] = inventory(config).calls
    assert _reads(call) == {"name": ("parameter", "track", 1)}


def test_a_name_that_reads_as_a_constant_is_the_parameter_it_names(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Screen.kt": """
                class Screen {
                    fun log(kEvent: String) {
                        analytics.logEvent(kEvent)
                    }
                    fun upper(EVENT: String) {
                        analytics.logEvent(EVENT)
                    }
                    fun property(kEvent: Event) {
                        analytics.logEvent(kEvent.name)
                    }
                    fun upperPath(EVENT: E) {
                        analytics.logEvent(EVENT.name)
                    }
                    fun typed(event: Event) {
                        analytics.logEvent(Event.NAME)
                    }
                    fun local() {
                        val SCREEN = pick()
                        analytics.logEvent(SCREEN)
                    }
                    fun constant(screen: String) {
                        analytics.logEvent(HOME_SCREEN)
                    }
                }
            """,
            "ios/Show.swift": """
                func show(home: String) {
                    analytics.logEvent(.home)
                }
            """,
        },
    )
    found = inventory(_config(root, LOG_EVENT_CONFIG))
    assert [_reads(call) for call in found.calls] == [
        # A parameter hides a constant of its name, whatever its case.
        {"name": ("parameter", "log", 2)},
        {"name": ("parameter", "upper", 5)},
        # A longer path through it is a property of that parameter.
        {"name": ("parameter_property", "property", 8)},
        {"name": ("parameter_property", "upperPath", 11)},
        # The head must be the parameter's exact name: its type's stays a constant.
        {"name": ("unknown_constant", None, None)},
        # Never a local, which may be one a block declared (the test below).
        {"name": ("unknown_constant", None, None)},
        # A constant no parameter is named like stays one.
        {"name": ("unknown_constant", None, None)},
        # A Swift shorthand names a case, never the parameter of its name.
        {"name": ("unknown_constant", None, None)},
    ]
    assert [forwarder.function for forwarder in found.forwarders] == ["log", "upper"]


def test_a_name_that_reads_as_a_constant_is_no_local_a_block_may_have_closed(
    tmp_path: Path,
) -> None:
    """A local is read only where its block is still open; past it, the name is a constant."""
    root = _repo(
        tmp_path,
        {
            "app/Report.kt": """
                fun report(kind: String) {
                    if (kind == "a") {
                        val EVENT = "a_open"
                        analytics.logEvent(EVENT)
                    }
                    analytics.logEvent(EVENT)
                }
            """,
            "ios/Report.swift": """
                func report(kind: String, value: String?) {
                    if let kEvent = value {
                        analytics.logEvent(kEvent)
                    }
                    analytics.logEvent(kEvent)
                }
            """,
            "web/report.ts": """
                import { EVENT } from "./gen/events"

                export function report(kind: string) {
                  if (kind === "a") {
                    const EVENT = "a_open"
                    analytics.logEvent(EVENT)
                  }
                  analytics.logEvent(EVENT)
                }
                export function each(names: string[]) {
                  names.forEach((n) => { const kName = n; analytics.logEvent(kName) })
                  analytics.logEvent(kName)
                }
            """,
        },
    )
    found = inventory(_config(root, LOG_EVENT_CONFIG))
    # After each block, and after the lambda, the name is a constant the scan
    # could not resolve, not the local. Inside, a local set to a constant is
    # read; one set to a variable (`if let`, `const kName = n`) is not.
    assert [(call.origin.path, call.origin.line) for call in found.calls] == [
        ("app/Report.kt", 4),
        ("app/Report.kt", 6),
        ("ios/Report.swift", 3),
        ("ios/Report.swift", 5),
        ("web/report.ts", 6),
        ("web/report.ts", 8),
        ("web/report.ts", 11),
        ("web/report.ts", 12),
    ]
    unknown = {"name": ("unknown_constant", None, None)}
    assert [_reads(call) for call in found.calls] == [
        {},
        unknown,
        unknown,
        unknown,
        {},
        unknown,
        unknown,
        unknown,
    ]
    assert [call.items[0].name for call in found.calls if call.fully_read] == ["a_open"] * 2


def test_unmapped_arguments_and_fields_read_from_default_labels(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/A.kt": """
                fun a() {
                    tracker.send(key = "opened", exclude = listOf("x"), params = mapOf("a" to 1))
                    analytics.logEvent("closed", bundle, extra)
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event:
            calls:
              - {function: "tracker.send"}
              - {function: "analytics.logEvent", positional: [name, properties]}
        """,
    )
    send, log = inventory(config).calls
    # No `args:`: every label goes to the field of its name (`params` to properties).
    assert send.default_label_fields == (("key", "key"), ("exclude", "exclude"))
    assert send.read.unmapped == ()
    assert log.default_label_fields == ()
    assert log.read.unmapped == ("#2",)


# --- calls that look like tracking but match no call spec ------------------------------
def test_unmatched_calls_that_look_like_tracking(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Events.kt": """
                object Events {
                    object Name {
                        const val Open = "open"
                        const val Closed = "closed"
                    }
                }
            """,
            "app/Screen.kt": """
                fun screen(parent: View) {
                    wrap(Events.Name.Open)
                    PageTrackerScope(type = "home")
                    analyticsHub.logOpen(screenId)
                    other.wrap(Events.Name.Closed)
                    analytics.logEvent(Events.Name.Closed.format(id))
                    analytics.logEvent(eventName(Events.Name.Open))
                    trackLater(analytics.logEvent("x"))
                    trackShownRows()
                    parent.requestDisallowInterceptTouchEvent(true)
                    SingleLiveEvent(x)
                    segments.add(Events.Name.Open)
                    analyticsHub.getConfig(x)
                    putString(Events.Name.Open)
                    EventObserver(x)
                    _navigate.value = Event(Destination.Detail(id))
                    Analytics.Event("opened")
                }
                fun <T> trackEvent(event: T) { println(event) }
            """,
            # Collections take an event constant too.
            "app/Sinks.kt": """
                fun sinks(names: MutableList<String>, stack: ArrayDeque<String>) {
                    mutableSetOf(Events.Name.Open)
                    hashSetOf(Events.Name.Open)
                    linkedSetOf(Events.Name.Open)
                    sortedSetOf(Events.Name.Open)
                    arrayListOf(Events.Name.Open)
                    listOfNotNull(Events.Name.Open)
                    setOfNotNull(Events.Name.Open)
                    mapOf(Events.Name.Open)
                    mutableMapOf(Events.Name.Open)
                    hashMapOf(Events.Name.Open)
                    List.of(Events.Name.Open)
                    Set.of(Events.Name.Open)
                    Map.of(Events.Name.Open, 1)
                    EnumSet.of(Events.Name.Open)
                    ImmutableList.of(Events.Name.Open)
                    Arrays.asList(Events.Name.Open)
                    names.addAll(Events.Name.Open)
                    stack.push(Events.Name.Open)
                }
            """,
            # The DOM's event plumbing: listeners, handlers, the events dispatched.
            "web/input.ts": """
                window.addEventListener("scroll", f);
                el.dispatchEvent(e);
                bus.onTrackEvent(p);
                handleEvent(e);
                emitter.addTrackingListener(cb);
                el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
                new Event("change");
                new CustomEvent("cart:updated", { detail });
                new UIEvent("resize");
                new KeyboardEvent("keydown", { key: "Enter" });
                new FocusEvent("focus");
                new WheelEvent("wheel");
                new InputEvent("input");
                new PointerEvent("pointerdown");
                new TouchEvent("touchstart");
                new DragEvent("drop");
                new CompositionEvent("compositionend");
                new ClipboardEvent("paste");
                new AnimationEvent("animationend");
                new TransitionEvent("transitionend");
                new MessageEvent("message", { data });
                new ErrorEvent("error");
                new ProgressEvent("progress");
                new PopStateEvent("popstate");
                new HashChangeEvent("hashchange");
                new StorageEvent("storage");
                new SubmitEvent("submit");
                new BeforeUnloadEvent("beforeunload");
                new PageTransitionEvent("pageshow");
            """,
        },
    )
    found = inventory(_config(root, LOG_EVENT_CONFIG))
    assert [
        (group.method, group.signal, group.calls, dict(group.receivers))
        for group in found.unmatched
    ] == [
        # An event-name constant passed to something no spec matches comes first.
        ("wrap", "constant", 2, {"": 1, "other": 1}),
        # Then by calls and method: the name says so (only a bare `Event(…)`
        # is the DOM's or a one-shot holder); a tracking vendor's verb.
        ("Event", "name", 1, {"Analytics": 1}),
        ("PageTrackerScope", "name", 1, {"": 1}),
        ("logOpen", "receiver", 1, {"analyticsHub": 1}),
    ]
    first = found.unmatched[0]
    assert (first.first.path, first.first.line, first.first.column) == ("app/Screen.kt", 2, 5)
    assert first.example == "wrap(Events.Name.Open)"


def test_an_assertion_or_a_hook_given_an_event_constant_is_not_tracking(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Events.kt": 'object Events { object Name { const val Open = "open" } }\n',
            "app/ScreenTest.kt": """
                fun opens(screen: Screen) {
                    expect(Events.Name.Open)
                    expect(screen.name).toBe(Events.Name.Open)
                    assertEquals(Events.Name.Open, screen.name)
                    assertThat(screen.name).isEqualTo(Events.Name.Open)
                    screen.name.shouldBe(Events.Name.Open)
                    useState(Events.Name.Open)
                    verify(tracker).send(eq(Events.Name.Open))
                    assertThat(screen.name, equalTo(Events.Name.Open))
                    screen.name.equals(Events.Name.Open)
                    relay(Events.Name.Open)
                }
            """,
        },
    )
    found = inventory(_config(root, LOG_EVENT_CONFIG))
    # They compare or keep the constant; only the call that passes it on is listed.
    assert [(group.method, group.signal) for group in found.unmatched] == [("relay", "constant")]


def test_unmatched_groups_sort_constants_first_then_by_calls(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Events.kt": 'object Events { object Name { const val Open = "open" } }\n',
            "app/A.kt": """
                fun a() {
                    trackClose(x)
                    trackOpen(x)
                    trackOpen(y)
                    trackShown(x)
                    trackShown(y)
                    trackShown(z)
                    zap(Events.Name.Open)
                }
            """,
        },
    )
    found = inventory(_config(root, LOG_EVENT_CONFIG))
    assert [(group.method, group.signal, group.calls) for group in found.unmatched] == [
        # The constant group first, with the fewest calls; then the most calls
        # first, whatever their method's name.
        ("zap", "constant", 1),
        ("trackShown", "name", 3),
        ("trackOpen", "name", 2),
        ("trackClose", "name", 1),
    ]


# App code a TypeScript repository names after its events and trackers, none of
# it tracking: query keys, hooks, setters, getters, factories, renderers, list
# keys, testing-library's events and a bare `event(…)` test helper.
TS_APP_CODE_NAMED_AFTER_EVENTS = """
    eventTypesKey(slug);
    projectEventsKey(slug, branch);
    eventHref(id);
    useEventRoster({});
    useProjectEventStream(slug);
    setEvent(value);
    setSelectedEventIds(ids);
    getEventMetrics(slug);
    isProjectEventType(type);
    hasEventTarget(row);
    makeEvent({});
    renderEventsPage([]);
    screenEvent(id);
    events(3);
    event({ name: "x" });
    getTrackers(org);
    updateTrackers(org, trackers);
    trackerFieldError(field, value);
    setTrackerOpen(true);
    withTrackerEdit(state);
    trackBy(index, item);
    trackById(index, item);
    trackByFn(index, item);
    TrackBy(index, item);
    useTrackBy(index);
    pageEvents(slug);
    useAnalyticsTab(tab);
    fireEvent(button, click);
    fireEvent.click(button);
    calendar.addEvent({ title });
    bus.emitEvent("saved");
    pc.addTrack(track, stream);
"""


def test_typescript_name_signal_leaves_out_app_code_named_after_events(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"web/app.tsx": TS_APP_CODE_NAMED_AFTER_EVENTS})
    found = inventory(_config(root, "project: demo\n"))
    assert found.unmatched == ()


def test_typescript_name_signal_keeps_tracking_calls(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "web/track.ts": """
                track("Signed Up");
                trackEvent("signup");
                trackPageView({});
                trackStructEvent({});
                trackSelfDescribingEvent({});
                track_pageview({});
                trackingPixel("home");
                TrackEvent("x");
                logEvent(analytics, "signup");
                logCustomEvent("x");
                sendEvent("x");
                sendEvents([]);
                recordEvent("x");
                reportEvent("x");
                captureEvent({});
                log_event("x");
                capture("x");
                screen("home");
                logScreenView({});
                logPurchase({});
                gtag.event("login", {});
                ReactGA.event({ category: "x" });
                event({ name: "fixture" });
                Countly.add_event({ key: "x" });
                useTrackEvent("x");
            """,
        },
    )
    found = inventory(_config(root, "project: demo\n"))
    assert sorted((group.method, group.signal) for group in found.unmatched) == sorted(
        (method, "name")
        for method in (
            "track",
            "trackEvent",
            "trackPageView",
            "trackStructEvent",
            "trackSelfDescribingEvent",
            "track_pageview",
            "trackingPixel",
            "TrackEvent",
            "logEvent",
            "logCustomEvent",
            "sendEvent",
            "sendEvents",
            "recordEvent",
            "reportEvent",
            "captureEvent",
            "log_event",
            "capture",
            "screen",
            "logScreenView",
            "logPurchase",
            "event",
            "add_event",
            "useTrackEvent",
        )
    )
    # `gtag.event` and `ReactGA.event` are one group; a bare `event(…)` is not in it.
    [event] = [group for group in found.unmatched if group.method == "event"]
    assert dict(event.receivers) == {"gtag": 1, "ReactGA": 1}


def test_typescript_tracking_receivers_are_still_listed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "web/app.ts": """
                tracker.sendOpen(screen);
                analytics.logOpen(screen);
            """,
        },
    )
    found = inventory(_config(root, "project: demo\n"))
    # Their names say nothing, but a tracking vendor's receiver calls a tracking verb.
    assert sorted((group.method, group.signal) for group in found.unmatched) == [
        ("logOpen", "receiver"),
        ("sendOpen", "receiver"),
    ]


def test_typescript_wrappers_named_after_their_sdk_are_listed(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "web/wrappers.ts": """
                amplitudeLogEvent("signup", {});
                firebaseLogEvent("x", {});
                gaEvent("cat", "act");
                gtagEvent("login", {});
                mixpanelTrack("x", {});
                segmentTrack("x", {});
                analyticsTrack("x", {});
                fbqTrack("Purchase", {});
                useMixpanelTrack("x");
            """,
        },
    )
    found = inventory(_config(root, "project: demo\n"))
    # No receiver to name the SDK: the name's first word does, and a later
    # `track` or `event` word says what it does with it.
    assert sorted((group.method, group.signal) for group in found.unmatched) == sorted(
        (method, "name")
        for method in (
            "amplitudeLogEvent",
            "firebaseLogEvent",
            "gaEvent",
            "gtagEvent",
            "mixpanelTrack",
            "segmentTrack",
            "analyticsTrack",
            "fbqTrack",
            "useMixpanelTrack",
        )
    )


@pytest.mark.parametrize(
    "imports",
    [
        'import { event } from "vue-gtag";',
        'import { config, event } from "@/lib/gtag";',
        'import ReactGA, { event } from "react-ga";',
        'const { event } = require("./analytics");',
    ],
)
def test_a_bare_event_a_tracking_module_exports_is_listed(tmp_path: Path, imports: str) -> None:
    root = _repo(tmp_path, {"web/app.ts": f'{imports}\nevent("login", {{}});\n'})
    found = inventory(_config(root, "project: demo\n"))
    assert [(group.method, group.signal, group.calls) for group in found.unmatched] == [
        ("event", "name", 1)
    ]


@pytest.mark.parametrize(
    "imports",
    [
        'import { event } from "./factories";',
        'import { track as event } from "vue-gtag";',
        "",
    ],
)
def test_a_bare_event_from_elsewhere_is_left_out(tmp_path: Path, imports: str) -> None:
    root = _repo(tmp_path, {"web/app.ts": f'{imports}\nevent("login", {{}});\n'})
    found = inventory(_config(root, "project: demo\n"))
    assert found.unmatched == ()


def test_a_typescript_hook_is_read_without_its_use(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "web/hooks.ts": """
                useScreenView("home");
                useLogScreenView("home");
                useTrackEvent("x");
                useTrackBy(index);
            """,
        },
    )
    found = inventory(_config(root, "project: demo\n"))
    # The five fixed names hold for a hook too, and so does the `trackBy` exclusion.
    assert sorted(group.method for group in found.unmatched) == [
        "useLogScreenView",
        "useScreenView",
        "useTrackEvent",
    ]


def test_name_signal_is_unchanged_outside_typescript(tmp_path: Path) -> None:
    # The same names in Kotlin are listed as before: the narrower rule is
    # TypeScript's and JavaScript's.
    kotlin = "\n".join(
        line.rstrip(";") for line in TS_APP_CODE_NAMED_AFTER_EVENTS.splitlines() if line.strip()
    )
    root = _repo(tmp_path, {"app/App.kt": f"fun app() {{\n{kotlin}\n}}\n"})
    found = inventory(_config(root, "project: demo\n"))
    methods = {group.method for group in found.unmatched if group.signal == "name"}
    assert {
        "eventTypesKey",
        "useEventRoster",
        "setEvent",
        "getTrackers",
        "trackerFieldError",
        "trackBy",
        "fireEvent",
        "addEvent",
        "event",
    } <= methods


def test_a_declaration_with_no_body_is_neither_a_call_nor_a_caller(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Tracker.kt": """
                interface Tracker {
                    fun <T : Any> trackEvent(event: T, props: Map<String, Any>)
                }
                fun close(tracker: Tracker) {
                    tracker.trackEvent("close", emptyMap())
                }
            """,
            "ios/Track.h": "void TrackEvent(NSString *name, NSDictionary *props);\n",
            "ios/Track.m": """
                void TrackEvent(NSString *name, NSDictionary *props) {
                    track(name, props);
                }
                void Opened(void) {
                    TrackEvent(@"opened", nil);
                }
            """,
            "src/AnalyticsTracker.java": """
                public interface AnalyticsTracker {
                    void trackEvent(String name, Map<String, Object> props);
                }
            """,
            "src/Base.java": """
                public abstract class Base {
                    public abstract void logEvent(String name, Bundle params);
                    void opened() {
                        logEvent("opened", null);
                    }
                }
            """,
            "src/Main.java": """
                class Main {
                    void open(AnalyticsTracker tracker) {
                        tracker.trackEvent("open", null);
                    }
                }
            """,
            "src/Tracker.java": """
                public class Tracker extends Base implements AnalyticsTracker {
                    public void trackEvent(String name, Map<String, Object> props) {
                        analytics.track(name, props);
                    }
                    public void logEvent(String name, Bundle params) {
                        analytics.track(name, params);
                    }
                }
            """,
            "web/tracker.ts": """
                export interface Tracker {
                  trackEvent(name: string, props: object);
                  logEvent(name, params);
                }
                tracker.trackEvent("shown", {});
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "track", positional: [name, properties]}]}
        """,
    )
    found = inventory(config)
    # An interface or abstract method, a prototype: only the calls next to them are listed.
    assert [
        (group.method, group.calls, group.first.path, group.first.line) for group in found.unmatched
    ] == [
        ("trackEvent", 3, "app/Tracker.kt", 5),
        ("TrackEvent", 1, "ios/Track.m", 5),
        ("logEvent", 1, "src/Base.java", 4),
    ]
    # ... and only those calls are counted as the forwarders' callers. Both
    # Java functions have one unmatched Java caller (the Kotlin and TypeScript
    # `trackEvent` calls are another language's), so their names order them.
    assert [
        (
            forwarder.function,
            forwarder.location.path,
            forwarder.callers.same_file,
            forwarder.callers.other_files,
            forwarder.callers.first_unmatched,
        )
        for forwarder in found.forwarders
    ] == [
        ("TrackEvent", "ios/Track.m", 1, 0, Location("ios/Track.m", 5, 5)),
        ("logEvent", "src/Tracker.java", 0, 1, Location("src/Base.java", 4, 9)),
        ("trackEvent", "src/Tracker.java", 0, 3, Location("app/Tracker.kt", 5, 5)),
    ]


def test_a_call_on_the_line_after_a_preprocessor_line_is_a_call(tmp_path: Path) -> None:
    screen = _repo(
        tmp_path / "screen",
        {
            "ios/Screen.m": """
                #import "Screen.h"

                @implementation Screen
                - (void)viewDidLoad {
                    [super viewDidLoad];
                #if DEBUG
                    [self debugSetup];
                #endif
                    TrackScreen(@"home", nil);
                #ifdef ANALYTICS_ENABLED
                    TrackEvent(@"open", nil);
                #endif
                    TrackEvent(@"close", nil);
                }
                @end
            """,
        },
    )
    found = inventory(_config(screen, "project: demo\n"))
    # Neither `endif` nor `ANALYTICS_ENABLED` is a return type: these are calls ...
    assert [
        (group.method, group.calls, group.first.line, group.first.column)
        for group in found.unmatched
    ] == [("TrackEvent", 2, 11, 5), ("TrackScreen", 1, 9, 5)]
    home = _repo(
        tmp_path / "home",
        {
            "ios/Home.m": """
                #import "Track.h"

                void LogScreen(NSString *screen) {
                    TrackScreen(screen, nil);
                }

                @implementation Home
                - (void)viewDidAppear:(BOOL)animated {
                #ifdef ANALYTICS_ENABLED
                    LogScreen(@"home");
                #endif
                }
                @end
            """,
        },
    )
    config = _config(
        home,
        """
        project: demo
        event_types:
          screen: {calls: [{function: "TrackScreen", positional: [name, properties]}]}
        """,
    )
    [forwarder] = inventory(config).forwarders
    # ... and one is its forwarder's caller.
    assert (forwarder.function, forwarder.callers.same_file, forwarder.callers.first_unmatched) == (
        "LogScreen",
        1,
        Location("ios/Home.m", 10, 5),
    )


def test_a_call_in_a_builder_chain_link_is_listed_with_its_matched_call(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Track.kt": """
                fun f(x: String) {
                    tracker.track(Structured("cat", "act").label(trackLabel(x)).value(3))
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          se: {preset: snowplow_structured}
        """,
    )
    found = inventory(config)
    [call] = found.calls
    label = call.read.fields["label"]
    assert (label.reason, label.value.expression) == ("function", "trackLabel(x)")
    # The link's argument is the matched call's label, not a call of its own.
    assert found.unmatched == ()


def test_a_call_in_a_chain_link_the_spec_does_not_map_is_a_call_of_its_own(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "web/checkout.ts": """
                export function checkout(order: Order) {
                  segment.track("checkout_started").then(() => trackPurchase(order))
                }
            """,
            "app/Open.kt": """
                fun show(id: String) {
                    analytics.logEvent("open", null).addOnSuccessListener(trackDelivered(id))
                    Structured("cat", "act").also(trackShown(id)).label(trackLabel(id))
                    Builder("built").label(trackDropped(id))
                    Structured("c", "a").also(Structured(trackInner(id), "y")).label(trackLabel(id))
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event:
            calls:
              - {function: "segment.track", positional: [name]}
              - {function: "analytics.logEvent", positional: [name, properties]}
              - {function: "Builder", positional: [name], chain: {label: null}}
          se: {preset: snowplow_structured}
        """,
    )
    found = inventory(config)
    # `.then(…)`, `.addOnSuccessListener(…)` and `.also(…)` are no part of the
    # call, before a link the spec reads or after one; `.label(…)` is, mapped
    # to a field or to null. A matched call in such a link is one of its own,
    # and what it reads is listed with it.
    assert [(group.method, group.first) for group in found.unmatched] == [
        ("trackDelivered", Location("app/Open.kt", 2, 59)),
        ("trackPurchase", Location("web/checkout.ts", 2, 48)),
        ("trackShown", Location("app/Open.kt", 3, 35)),
    ]
    label = found.calls[1].read.fields["label"]
    assert (label.reason, label.value.expression) == ("function", "trackLabel(id)")


def test_an_unmatched_example_is_one_line_cut_at_the_limit(tmp_path: Path) -> None:
    arguments = ",\n    ".join(f"Events.Name.Open{number}" for number in range(12))
    root = _repo(
        tmp_path,
        {
            "app/Events.kt": 'object Events { object Name { const val Open0 = "open" } }\n',
            "app/A.kt": f"fun a() {{\n  relay({arguments})\n}}\n",
        },
    )
    [group] = inventory(_config(root, LOG_EVENT_CONFIG)).unmatched
    assert "\n" not in group.example and "  " not in group.example
    assert len(group.example) == inventory_module.EXAMPLE_MAX
    assert group.example.startswith("relay(Events.Name.Open0, Events.Name.Open1,")
    assert group.example.endswith("...")


# --- forwarders ----------------------------------------------------------------------
def test_forwarders_count_their_callers_by_name(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Home.kt": """
                class Home {
                    fun <T> zeta(event: T) {
                        analytics.track(event)
                    }
                    fun gamma(name: String) {
                        analytics.track(name)
                    }
                    fun beta(name: String) {
                        analytics.track(name)
                    }
                    fun alpha(name: String) {
                        analytics.track(name)
                    }
                    fun report(name: String) {
                        analytics.track(name)
                    }
                    fun show() {
                        zeta("home_shown")
                        zeta("home_closed")
                        gamma("home_gamma")
                        beta("home_beta")
                        report("home_reported")
                    }
                }
            """,
            "app/Other.kt": """
                fun other() {
                    gamma("other_shown")
                }
            """,
            "ios/ScreenView.swift": """
                struct ScreenView {
                    init(event: String) {
                        analytics.track(event)
                    }
                }
                func show() {
                    _ = ScreenView(event: "home")
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event:
            calls:
              - {function: "analytics.track", name_arg: 0}
              - {function: "report", name_arg: 0}
        """,
    )
    found = inventory(config)
    summary = [
        (
            forwarder.function,
            forwarder.location.path,
            forwarder.location.line,
            forwarder.calls,
            [(p.name, p.index, p.label, p.targets) for p in forwarder.parameters],
            (
                forwarder.callers.same_file,
                forwarder.callers.same_file_matched,
                forwarder.callers.other_files,
                forwarder.callers.other_files_matched,
            ),
        )
        for forwarder in found.forwarders
    ]
    event, name = [("event", 0, "event", ("name",))], [("name", 0, "name", ("name",))]
    assert summary == [
        # Unmatched callers in its own file first: its calls want a call spec. A
        # generic function's declaration, a call to `find_calls`, is none of them.
        ("zeta", "app/Home.kt", 2, 1, event, (2, 0, 0, 0)),
        # As many there: then unmatched callers elsewhere.
        ("gamma", "app/Home.kt", 5, 1, name, (1, 0, 1, 0)),
        # A Swift initializer is called by its type's name.
        ("ScreenView", "ios/ScreenView.swift", 2, 1, event, (1, 0, 0, 0)),
        ("beta", "app/Home.kt", 8, 1, name, (1, 0, 0, 0)),
        # None unmatched, every caller matched or none at all: by function name.
        ("alpha", "app/Home.kt", 11, 1, name, (0, 0, 0, 0)),
        ("report", "app/Home.kt", 14, 1, name, (1, 1, 0, 0)),
    ]
    assert [
        None if first is None else (first.path, first.line)
        for first in (forwarder.callers.first_unmatched for forwarder in found.forwarders)
    ] == [
        ("app/Home.kt", 18),
        ("app/Home.kt", 20),
        ("ios/ScreenView.swift", 7),
        ("app/Home.kt", 21),
        None,
        None,
    ]


def test_a_forwarder_found_only_elsewhere_points_at_its_first_caller_there(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/A.kt": "fun relay(event: String) = analytics.track(event)\n",
            "app/B.kt": 'fun b() {\n    relay("b_shown")\n}\n',
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "analytics.track", name_arg: 0}]}
        """,
    )
    [forwarder] = inventory(config).forwarders
    callers = forwarder.callers
    assert (callers.same_file, callers.other_files) == (0, 1)
    assert callers.first_unmatched is not None
    assert (callers.first_unmatched.path, callers.first_unmatched.line) == ("app/B.kt", 2)


def test_a_forwarder_s_own_body_holds_none_of_its_callers(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Analytics.kt": """
                class Analytics(private val firebaseAnalytics: FirebaseAnalytics) {
                    fun logEvent(event: String, params: Bundle) {
                        if (params.isEmpty) logEvent(event, defaults)
                        firebaseAnalytics.logEvent(event, params)
                    }
                    fun opened() {
                        logEvent("opened", bundle)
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
          event:
            calls: [{function: "firebaseAnalytics.logEvent", positional: [name, properties]}]
        """,
    )
    [forwarder] = inventory(config).forwarders
    callers = forwarder.callers
    # The call it forwards to and its call of itself share its name, not its callers.
    assert (callers.same_file, callers.same_file_matched, callers.other_files) == (1, 0, 0)
    assert callers.first_unmatched == Location("app/Analytics.kt", 7, 9)


def test_each_forwarder_of_a_name_leaves_out_only_its_own_body(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Analytics.kt": """
                class Analytics {
                    fun log(event: String) { fun log(event: String, n: Int) {
                        client.track(event, a)
                        log("deep", n)
                    }
                        client.track(event, b)
                        log("inner", 1)
                    }
                    fun log(event: String, flag: Boolean) {
                        if (flag) log("nested")
                        client.track(event, c)
                    }
                    fun closed() { log("after") }
                }
            """,
            "app/Relay.kt": """
                fun outer() {
                    fun relay(event: String) = client.track(event, a)
                    relay("next")
                }
            """,
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "client.track", positional: [name, properties]}]}
        """,
    )
    # Line 2 declares two `log`s, one inside the other: one forwarder, whose
    # bodies hold `log("deep", n)` (both of them) and `log("inner", 1)`. The
    # overload on line 9 holds `log("nested")`. `relay`'s body ends where
    # `relay("next")` starts.
    assert [
        (
            forwarder.location,
            forwarder.calls,
            forwarder.callers.same_file,
            forwarder.callers.first_unmatched,
        )
        for forwarder in inventory(config).forwarders
    ] == [
        (Location("app/Analytics.kt", 9), 1, 3, Location("app/Analytics.kt", 4, 9)),
        (Location("app/Analytics.kt", 2), 2, 2, Location("app/Analytics.kt", 10, 19)),
        (Location("app/Relay.kt", 2), 1, 1, Location("app/Relay.kt", 3, 5)),
    ]


def test_no_call_is_tested_against_each_overload_s_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twenty overloads of one name, and twenty calls of it besides theirs."""
    overloads = "".join(
        f"    fun track(name: String, a{number}: Int) {{ client.track(name, props) }}\n"
        for number in range(20)
    )
    calls = "".join(f'        track("e{number}", {number})\n' for number in range(20))
    root = _repo(
        tmp_path,
        {"app/Tracker.kt": f"class Tracker {{\n{overloads}    fun all() {{\n{calls}    }}\n}}\n"},
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "client.track", positional: [name, properties]}]}
        """,
    )
    asked = 0
    holds = FunctionScope.holds

    def counted(self: FunctionScope, index: int) -> bool:
        nonlocal asked
        asked += 1
        return holds(self, index)

    monkeypatch.setattr(FunctionScope, "holds", counted)
    found = inventory(config)
    # Each overload's own call of `track` is left out of its callers, and only that.
    assert {
        (forwarder.callers.same_file, forwarder.callers.same_file_matched)
        for forwarder in found.forwarders
    } == {(39, 19)}
    # Each matched call asks for the function it sits in. Asking each overload
    # about each of the 40 calls of `track` would be 800 questions more.
    assert asked <= 2 * len(found.calls)


def test_an_initializer_is_a_forwarder_under_its_type_s_name(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Home.swift": """
                final class HomeViewController: UIViewController {
                    init() {
                        super.init(nibName: nil, bundle: nil)
                    }
                    func show() {
                        _ = ScreenView(screen: currentScreenName)
                    }
                }
            """,
            "App/ScreenView.swift": """
                struct ScreenView {
                    init(screen: String) {
                        analytics.track(screen)
                    }
                    init() {
                        self.init(screen: "home")
                    }
                }
            """,
            "web/main.ts": """
                export function boot() {
                  new PageView(location.pathname)
                }
            """,
            "web/page.ts": """
                export class PageView {
                  constructor(page: string) {
                    analytics.track(page)
                  }
                }
                export const Untyped = class {
                  constructor(page: string) {
                    analytics.track(page)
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
          event: {calls: [{function: "analytics.track", name_arg: 0}]}
        """,
    )
    found = inventory(config)
    # The parameter is the initializer's own.
    assert [_reads(call) for call in found.calls] == [
        {"name": ("parameter", "init", 2)},
        {"name": ("parameter", "constructor", 2)},
        {"name": ("parameter", "constructor", 7)},
    ]
    # ... and it says which type it builds, unless the scan cannot name it.
    assert [
        None
        if call.read.name is None or call.read.name.declared is None
        else call.read.name.declared.type
        for call in found.calls
    ] == ["ScreenView", "PageView", None]
    # Its callers write its type's name, never `super.init` or `self.init`. A
    # class with no name has no callers to count: it is left out.
    assert [
        (
            forwarder.function,
            forwarder.location.path,
            forwarder.location.line,
            forwarder.callers.other_files,
            forwarder.callers.first_unmatched,
        )
        for forwarder in found.forwarders
    ] == [
        ("PageView", "web/page.ts", 2, 1, Location("web/main.ts", 2, 7)),
        ("ScreenView", "App/ScreenView.swift", 2, 1, Location("App/Home.swift", 6, 13)),
    ]
    assert [forwarder.callers.same_file for forwarder in found.forwarders] == [0, 0]


EXPLICIT_INIT_SOURCES = {
    "App/Home.swift": """
        final class HomeViewController: UIViewController {
            func show() {
                _ = ScreenView(screen: "home")
                _ = ScreenView.init(screen: "settings")
                _ = UI.ScreenView.init(screen: "profile")
                let implicit: ScreenView = .init(screen: "about")
                _ = factory().init(screen: "factory")
                _ = metatype.init(screen: "metatype")
            }
        }
    """,
    "App/ScreenView.swift": """
        struct ScreenView {
            init(screen: String) {
                analytics.track(screen)
            }
            init() {
                self.init(screen: "default")
            }
            static func make() -> ScreenView {
                Self.init(screen: "made")
            }
        }
    """,
}


def test_a_swift_type_s_init_called_by_name_is_a_call_of_the_type(tmp_path: Path) -> None:
    root = _repo(tmp_path, EXPLICIT_INIT_SOURCES)
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "analytics.track", name_arg: 0}]}
        """,
    )
    [forwarder] = inventory(config).forwarders
    # `ScreenView(…)`, `ScreenView.init(…)`, `UI.ScreenView.init(…)` and the
    # implicit `.init(…)` of a constant declared a `ScreenView` are its
    # callers. A call's result or a variable is no type name, and
    # `self.init`, `Self.init` are its own.
    assert forwarder.function == "ScreenView"
    callers = forwarder.callers
    assert (callers.same_file, callers.other_files, callers.other_files_same_language) == (0, 4, 4)
    assert callers.first_unmatched == Location("App/Home.swift", 3, 13)


def test_a_spec_for_a_swift_type_matches_its_init_called_by_name(tmp_path: Path) -> None:
    root = _repo(tmp_path, EXPLICIT_INIT_SOURCES)
    config = _config(
        root,
        """
        project: demo
        event_types:
          event:
            calls:
              - {function: "analytics.track", name_arg: 0}
              - {function: "ScreenView", args: {screen: name}}
        """,
    )
    # The scan reads all four spellings of the call, and only those.
    assert [(item.origin.path, item.name) for item in scan(config).items] == [
        ("App/Home.swift", "home"),
        ("App/Home.swift", "settings"),
        ("App/Home.swift", "profile"),
        ("App/Home.swift", "about"),
        ("App/ScreenView.swift", None),
    ]
    # So the forwarder's callers are all matched.
    [forwarder] = inventory(config).forwarders
    callers = forwarder.callers
    assert (callers.other_files, callers.other_files_matched) == (4, 4)
    assert callers.first_unmatched is None


def test_a_spec_for_a_swift_type_s_init_matches_nothing_in_another_language(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Main.kt": 'fun main() {\n    ScreenView.init("home")\n}\n',
            "App/Main.swift": 'func main() {\n    ScreenView.init("home")\n}\n',
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "ScreenView", name_arg: 0}]}
        """,
    )
    # Only Swift calls an initializer `init`.
    assert [item.origin.path for item in scan(config).items] == ["App/Main.swift"]


IMPLICIT_INIT_SOURCES = {
    "App/Screens.swift": """
        final class Screens {
            let declared: ScreenView = .init(screen: "declared")
            var optional: ScreenView? = .init(screen: "optional")
            var computed: ScreenView { .init(screen: "computed") }
            let qualified: UI.ScreenView = .init(screen: "qualified")
            func show(view: ScreenView = .init(screen: "default")) {
                let a = 1, listed: ScreenView = .init(screen: "listed")
            }
            func make() -> ScreenView { .init(screen: "returned") }
            func labelled(at place: ScreenView = .init(screen: "labelled")) {}
        }
    """,
    "App/Other.swift": """
        final class Other {
            var view: ScreenView
            func show(kind: Kind) {
                let untyped = .init(screen: "untyped")
                view = .init(screen: "assigned")
                tracker.track(.init(screen: "argument"))
                let page: PageView = .init(screen: "page")
                let lower: screenView = .init(screen: "lower")
                let boxed: Box<ScreenView> = .init(screen: "boxed")
                switch kind {
                case .a: view = .init(screen: "case")
                default: break
                }
            }
            func made() -> ScreenView {
                return .init(screen: "return")
            }
            static func create() -> Self { .init(screen: "self") }
        }
    """,
    "App/ScreenView.swift": """
        struct ScreenView {
            init(screen: String) {
                analytics.track(screen)
            }
        }
    """,
}


def test_a_spec_for_a_swift_type_matches_an_implicit_init_its_declaration_names(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, IMPLICIT_INIT_SOURCES)
    config = _config(
        root,
        """
        project: demo
        event_types:
          event:
            calls:
              - {function: "analytics.track", name_arg: 0}
              - {function: "ScreenView", args: {screen: name}}
        """,
    )
    # A constant, an optional or computed property, a parameter's default and
    # a function's body name the type the `.init(…)` builds. With no type
    # written next to it (untyped, assigned, an argument, `return`), another
    # type, a lowercase name, a generic or `Self`, it stays unmatched.
    assert [(item.origin.path, item.name) for item in scan(config).items] == [
        ("App/ScreenView.swift", None),
        ("App/Screens.swift", "declared"),
        ("App/Screens.swift", "optional"),
        ("App/Screens.swift", "computed"),
        ("App/Screens.swift", "qualified"),
        ("App/Screens.swift", "default"),
        ("App/Screens.swift", "listed"),
        ("App/Screens.swift", "returned"),
        ("App/Screens.swift", "labelled"),
    ]


def test_an_implicit_init_its_declaration_names_is_a_caller_of_the_type(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, IMPLICIT_INIT_SOURCES)
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "analytics.track", name_arg: 0}]}
        """,
    )
    [forwarder] = inventory(config).forwarders
    assert forwarder.function == "ScreenView"
    callers = forwarder.callers
    # The eight in Screens.swift; none of the ones in Other.swift.
    assert (callers.other_files, callers.other_files_same_language) == (8, 8)
    assert callers.first_unmatched == Location("App/Screens.swift", 2, 33)


def test_an_implicit_init_of_another_type_is_no_caller_of_the_spec_type(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Main.swift": "func main() {\n"
            '    let page: PageView = .init(screen: "page")\n'
            '    let screen: ScreenView = .init(screen: "screen")\n'
            "}\n",
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "PageView", args: {screen: name}}]}
        """,
    )
    # Only the `.init` its declaration types a `PageView` is read.
    assert [item.name for item in scan(config).items] == ["page"]


def test_an_implicit_init_of_a_generic_placeholder_stays_of_no_known_type(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "App/Log.swift": "protocol Trackable { associatedtype Payload }\n"
            'func log<Event: Trackable>(e: Event = .init(name: "generic")) {}\n'
            "struct Box<Item, Other: Sequence<Int>> {\n"
            '    let item: Item = .init(name: "member")\n'
            "}\n"
            "extension Trackable {\n"
            '    func send(p: Payload = .init(name: "associated")) {}\n'
            '    func make() -> Self.Payload { .init(name: "qualified") }\n'
            "}\n"
            "func pair<S: Sequence<(Int, Int)>, Event: Trackable>(\n"
            '    s: S, e: Event = .init(name: "after a tuple")\n'
            ") {}\n",
            "App/Main.swift": 'let e: Event = .init(name: "concrete")\n',
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event:
            calls:
              - {function: "Event", args: {name: name}}
              - {function: "Item", args: {name: name}}
              - {function: "Payload", args: {name: name}}
              - {pattern: "\\\\w*Event", args: {name: name}}
        """,
    )
    # `Event`, `Item` and `Payload` in Log.swift are placeholders the caller
    # chooses; in Main.swift, which declares none, `Event` is a type.
    assert [(item.origin.path, item.name) for item in scan(config).items] == [
        ("App/Main.swift", "concrete"),
    ]


def test_callers_elsewhere_are_also_counted_in_the_forwarder_s_own_language(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/Tracking.kt": "object Tracking {\n"
            "    fun track(event: String) = analytics.logEvent(event)\n"
            "}\n",
            "app/Home.kt": 'fun home() {\n    Tracking.track("home")\n}\n',
            # Java calls the Kotlin wrapper: a caller by name, of another language.
            "app/Legacy.java": (
                'class Legacy {\n  void a() { Tracking.INSTANCE.track("legacy"); }\n}\n'
            ),
            # Another function of the same name, in Swift.
            "ios/Shop.swift": 'func shop() {\n    tracker.track("shop")\n}\n',
            "web/page.ts": "export function page(path: string) {\n  analytics.logEvent(path)\n}\n",
            # A `.js` file is in the language of a `.ts` one.
            "web/main.js": 'page("/")\n',
            "web/other.kt": 'fun other() {\n    page("/")\n}\n',
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "analytics.logEvent", name_arg: 0}]}
        """,
    )
    found = {forwarder.function: forwarder for forwarder in inventory(config).forwarders}
    assert (found["track"].language, found["page"].language) == ("kotlin", "ts")
    track = found["track"].callers
    # By name, as before: every language.
    assert (track.same_file, track.other_files, track.other_files_matched) == (0, 3, 0)
    assert track.first_unmatched == Location("app/Home.kt", 2, 5)
    # In Kotlin only: the Swift `tracker.track` and the Java call are left out.
    assert (track.other_files_same_language, track.other_files_same_language_matched) == (1, 0)
    assert track.first_unmatched_same_language == Location("app/Home.kt", 2, 5)
    page = found["page"].callers
    assert (page.other_files, page.other_files_same_language) == (2, 1)
    assert page.first_unmatched == Location("web/main.js", 1, 1)
    assert page.first_unmatched_same_language == Location("web/main.js", 1, 1)


def test_forwarders_are_ordered_by_their_unmatched_callers_in_their_own_language(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/W.kt": "object W {\n"
            "    fun alpha(name: String) { analytics.track(name) }\n"
            "    fun beta(name: String) { analytics.track(name) }\n"
            "}\n",
            # Three calls of `alpha`, all from Java: none counted in Kotlin.
            "app/J.java": 'class J {\n  void f() { alpha("a"); alpha("b"); alpha("c"); }\n}\n',
            "app/K.kt": 'fun k() {\n    W.beta("x"); W.beta("y")\n}\n',
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "analytics.track", name_arg: 0}]}
        """,
    )
    # `beta` has two unmatched Kotlin callers, `alpha` none: `beta` comes first,
    # though `alpha` has more calls by name in every language.
    found = inventory(config).forwarders
    assert [forwarder.function for forwarder in found] == ["beta", "alpha"]
    assert [forwarder.callers.other_files for forwarder in found] == [2, 3]


def test_a_swift_type_s_init_through_its_metatype_is_a_call_of_the_type(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "ios/S.swift": "struct Screen {\n"
            "    init(screen: String) { analytics.track(screen) }\n"
            "}\n"
            "func f() {\n"
            '    _ = Screen.self.init(screen: "a")\n'
            '    _ = Screen.init(screen: "b")\n'
            '    _ = Self.self.init(screen: "c")\n'
            "}\n",
        },
    )
    track = '{function: "analytics.track", name_arg: 0}'
    listed = _config(root, f"project: demo\nevent_types:\n  event: {{calls: [{track}]}}\n")
    # `Screen.self.init(…)` is the call `Screen(…)`; `Self.self.init` names no type.
    [forwarder] = inventory(listed).forwarders
    assert (forwarder.function, forwarder.callers.same_file) == ("Screen", 2)
    assert forwarder.callers.first_unmatched == Location("ios/S.swift", 5, 9)
    spec = '{function: "Screen", args: {screen: name}}'
    config = _config(root, f"project: demo\nevent_types:\n  event: {{calls: [{track}, {spec}]}}\n")
    # A spec for `Screen` reads both spellings.
    assert [item.name for item in scan(config).items if item.name is not None] == ["a", "b"]


def test_a_pattern_spec_matches_a_swift_type_s_init_called_by_name(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/S.swift": "func f() {\n"
            '    tracker.track(ScreenView(name: "home"))\n'
            '    tracker.track(ScreenView.init(name: "settings"))\n'
            '    tracker.track(SPScreenView.self.init(name: "about"))\n'
            '    let typed: ScreenView = .init(name: "typed")\n'
            '    tracker.track(.init(name: "untyped"))\n'
            "}\n",
            # Only Swift calls an initializer `init`.
            "app/S.kt": 'fun f() {\n    tracker.track(ScreenView.init(name = "kotlin"))\n}\n',
        },
    )
    # The Snowplow preset matches the type with a `pattern:`.
    config = _config(
        root,
        """
        project: demo
        event_types:
          screen: {preset: snowplow_screen_view}
        """,
    )
    assert [(item.origin.path, item.name) for item in scan(config).items] == [
        ("App/S.swift", "home"),
        ("App/S.swift", "settings"),
        ("App/S.swift", "about"),
        ("App/S.swift", "typed"),
    ]


def test_the_other_snowplow_presets_read_a_typed_implicit_init(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "App/S.swift": "func f() {\n"
            '    let a: Structured = .init(category: "shop", action: "buy")\n'
            '    let b: SelfDescribing = .init(schema: "iglu:com.acme/open/jsonschema/1-0-0",'
            " payload: [:])\n"
            '    tracker.track(.init(category: "shop", action: "untyped"))\n'
            "}\n",
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          se: {preset: snowplow_structured}
          custom: {preset: snowplow_self_describing}
        """,
    )
    # The typed ones on lines 2 and 3; the untyped argument stays unmatched.
    assert [item.origin.line for item in scan(config).items] == [2, 3]


def test_the_first_unmatched_caller_in_the_language_skips_other_languages(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "a/Other.swift": 'func a() {\n    relay("swift")\n}\n',
            "b/Relay.kt": "fun relay(event: String) = analytics.logEvent(event)\n",
            "c/Caller.kt": 'fun c() {\n    relay("kotlin")\n}\n',
        },
    )
    config = _config(
        root,
        """
        project: demo
        event_types:
          event: {calls: [{function: "analytics.logEvent", name_arg: 0}]}
        """,
    )
    [forwarder] = inventory(config).forwarders
    callers = forwarder.callers
    # By name, the first is the Swift call; in Kotlin, the Kotlin one.
    assert callers.first_unmatched == Location("a/Other.swift", 2, 5)
    assert callers.first_unmatched_same_language == Location("c/Caller.kt", 2, 5)


# --- the inventory as a whole ----------------------------------------------------------
def test_the_inventory_lists_exactly_the_items_scan_sends(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "Tracking/AppEvents.swift": SWIFT_ENUMS,
            "Feature/HomeView.swift": SWIFT_FEATURE,
            "Feature/Checkout.ts": """
                analytics.track("Checkout Started", { total, currency: "EUR" });
                amplitude.getInstance().logEvent(`Plan ${planId} Selected`, { plan: planId });
                trackStructEvent({ category: "checkout", action: "submit", label: 'card' });
            """,
        },
    )
    config = _config(
        root,
        WRAPPER_CONFIG
        + "  track: {preset: segment_track}\n"
        + "  amp: {preset: amplitude_log_event}\n"
        + "  st: {preset: snowplow_structured}\n",
    )
    found = inventory(config)
    outcome = scan(config)
    assert tuple(item for call in found.calls for item in call.items) == outcome.items
    assert found.files == outcome.files == 2
    assert len(found.calls) == outcome.calls
    assert [call.origin for call in found.calls] == [item.origin for item in outcome.items]
    # Files in sorted order: the TypeScript calls come first, then the Swift
    # wrapper, whose second call passes a label the scan cannot read.
    assert [call.fully_read for call in found.calls] == [True, True, True, True, False]
    assert [call.sent for call in found.calls] == [True] * 5


def test_an_inventory_needs_no_event_types(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"web/a.ts": 'analytics.track("Signed Up", { plan: "pro" });\n'})
    config = _config(root, "project: demo\n")
    with pytest.raises(TriplConfigError, match="names no event types"):
        scan(config)
    found = inventory(config)
    assert (found.calls, found.forwarders, found.files) == ((), (), 1)
    assert [(group.method, group.signal) for group in found.unmatched] == [("track", "name")]


def test_discovery_stops_at_its_file_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(
        tmp_path,
        {name: 'analytics.track("x");\n' for name in ("a.ts", "b.ts", "c.ts")} | {"notes.md": "x"},
    )
    config = _config(root, "project: demo\n")
    monkeypatch.setattr(inventory_module, "MAX_DISCOVERY_FILES", 2)
    capped = inventory(config, discovery=True)
    assert (capped.files, capped.truncated) == (2, True)
    monkeypatch.setattr(inventory_module, "MAX_DISCOVERY_FILES", 3)
    whole = inventory(config, discovery=True)
    assert (whole.files, whole.truncated) == (3, False)
    # With a config the user chose `sources:`: no cap.
    monkeypatch.setattr(inventory_module, "MAX_DISCOVERY_FILES", 1)
    assert (inventory(config).files, inventory(config).truncated) == (3, False)


# --- the gate's base scan ------------------------------------------------------------------
def test_base_items_reads_the_snapshot_in_place_of_the_tree(tmp_path: Path) -> None:
    """Added files are absent, changed ones read as they were, deleted ones walked again."""
    root = _repo(
        tmp_path,
        {
            "src/kept.ts": "track('kept_now')\n",
            "src/added.ts": "track('brand_new')\n",
            "src/renamed.ts": "import { NAME } from './consts'\ntrack(NAME)\n",
        },
    )
    config = _config(
        root,
        """
        sources: ["src/**"]
        event_types:
          event:
            calls: [{function: track, name_arg: 0}]
        """,
    )
    snapshot = Snapshot(
        texts={
            root / "src/kept.ts": "track('kept_then')\n",
            root / "src/added.ts": None,
            # A rename's base text, at its new path.
            root / "src/renamed.ts": "import { NAME } from './consts'\ntrack(NAME)\n",
            root / "src/consts.ts": "export const NAME = 'from_a_deleted_file'\n",
        },
        deleted=((root / "src/consts.ts", "src/consts.ts"),),
    )
    found = {(item.origin.path, item.name) for item in base_items(config, snapshot)}
    assert found == {
        ("src/kept.ts", "kept_then"),
        ("src/renamed.ts", "from_a_deleted_file"),
    }
    # Today's tree: the deleted constant is gone, so the renamed call is dynamic.
    now = {(item.origin.path, item.name) for item in scan(config).items}
    assert now == {
        ("src/kept.ts", "kept_now"),
        ("src/added.ts", "brand_new"),
        ("src/renamed.ts", None),
    }


# --- a parameter passed on as the object argument -----------------------------------
OBJECT_SPECS = """
    project: demo
    event_types:
      se: {preset: snowplow_structured}
      ev:
        calls:
          - {function: "track", positional: [name], object_arg: 1}
"""


def _objects(found: Inventory) -> list[tuple[str, str, int] | tuple[str] | None]:
    """Per call, its unread object argument: the reason, and the function and line it names."""
    listed: list[tuple[str, str, int] | tuple[str] | None] = []
    for call in found.calls:
        unread = call.read.unread_object
        if unread is None:
            listed.append(None)
        elif unread.declared is None:
            listed.append((unread.reason,))
        else:
            listed.append((unread.reason, unread.declared.function, unread.declared.line))
    return listed


def test_a_function_that_passes_its_parameter_on_as_the_object_is_a_forwarder(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "web/t.ts": """
                export function send(evt: StructuredEvent) {
                  trackStructEvent(evt);
                }
                export function inner(evt: Wrapper) {
                  trackStructEvent(evt.inner);
                }
                export function built() {
                  const made = build();
                  trackStructEvent(made);
                }
                export function constant(EVT: StructuredEvent) {
                  trackStructEvent(EVT);
                }
                export function both(name: string, props: Props) {
                  track(name, props);
                  track("opened", props);
                }
                trackStructEvent(loose);
            """,
            "web/use.ts": """
                send({ category: "checkout", action: "tap" });
                send(other);
            """,
        },
    )
    found = inventory(_config(root, OBJECT_SPECS))
    # The object argument is explained from the function the call sits in, as
    # a target's value is. A parameter named like a constant is that parameter.
    assert _objects(found) == [
        ("parameter", "send", 1),
        ("parameter_property", "inner", 4),
        ("local", "built", 8),
        ("parameter", "constant", 11),
        ("parameter", "both", 14),
        ("parameter", "both", 14),
        ("variable",),
    ]
    # The reason stays `not_passed`, on the name: the counts do not move.
    assert _dynamic_reasons(found)[:4] == [{"name": "not_passed"}] * 4
    assert _dynamic_reasons(found)[4:] == [{"name": "parameter"}, {}, {"name": "not_passed"}]
    # Only a bare parameter makes a forwarder: a property of one is set where
    # its object is built, and a local is not the callers' to give.
    forwarders = {forwarder.function: forwarder for forwarder in found.forwarders}
    assert sorted(forwarders) == ["both", "constant", "send"]
    assert forwarders["send"].parameters == (
        ForwardedParameter("evt", 0, None, (), object_argument=True),
    )
    assert forwarders["constant"].parameters == (
        ForwardedParameter("EVT", 0, None, (), object_argument=True),
    )
    # One parameter as the name, another as the object; two calls forward one.
    assert forwarders["both"].parameters == (
        ForwardedParameter("name", 0, None, ("name",)),
        ForwardedParameter("props", 1, None, (), object_argument=True),
    )
    assert forwarders["both"].calls == 2
    # Its callers are counted like any forwarder's, and it is listed first.
    assert found.forwarders[0].function == "send"
    callers = forwarders["send"].callers
    assert (callers.same_file, callers.other_files, callers.other_files_matched) == (0, 2, 0)
    assert callers.first_unmatched == Location("web/use.ts", 1, 1)


def test_an_initializer_that_passes_its_parameter_on_as_the_object_is_listed_by_its_type(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "web/page.ts": """
                export class PageView {
                  constructor(evt: StructuredEvent) {
                    trackStructEvent(evt);
                  }
                }
                export const Untyped = class {
                  constructor(evt: StructuredEvent) {
                    trackStructEvent(evt);
                  }
                }
                new PageView({ category: "page", action: "view" });
            """,
        },
    )
    found = inventory(_config(root, OBJECT_SPECS))
    assert _objects(found) == [("parameter", "constructor", 2), ("parameter", "constructor", 7)]
    # Under the name its callers write; one in an anonymous class has none.
    [forwarder] = found.forwarders
    assert (forwarder.function, forwarder.location) == ("PageView", Location("web/page.ts", 2))
    assert forwarder.parameters == (ForwardedParameter("evt", 0, None, (), object_argument=True),)
    assert forwarder.callers.same_file == 1


def test_an_object_forwarder_in_each_language_carries_the_label_its_callers_write(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "ios/A.swift": """
                func send(evt: [String: Any]) {
                    logObj(evt)
                }
                func plain(_ evt: [String: Any]) {
                    logObj(evt)
                }
                func renamed(with evt: [String: Any]) {
                    logObj(evt)
                }
                func use() {
                    send(evt: ["name": "x"])
                    plain(["name": "y"])
                }
            """,
            "app/K.kt": """
                fun sendK(evt: Map<String, Any>) { logObj(evt) }
                fun useK() {
                    sendK(mapOf("name" to "y"))
                    sendK(evt = mapOf("name" to "z"))
                }
            """,
            "app/J.java": """
                class J {
                    void sendJ(Map<String, Object> evt) { logObj(evt); }
                }
            """,
            "o/A.m": """
                @implementation A
                - (void)send:(NSDictionary *)evt {
                    logObj(evt);
                }
                void cfun(NSDictionary *evt) {
                    logObj(evt);
                }
                @end
            """,
        },
    )
    specs = """
        project: demo
        event_types:
          ev:
            calls:
              - {function: "logObj", object_arg: 0, args: {name: name}}
              - {function: "send", object_arg: 0, args: {name: name}}
              - {function: "plain", object_arg: 0, args: {name: name}}
              - {function: "sendK", object_arg: 0, args: {name: name}}
    """
    found = inventory(_config(root, specs))
    forwarders = {forwarder.function: forwarder.parameters for forwarder in found.forwarders}
    # The label is what a caller may write: Swift's external one (none for
    # `_`), the name itself in Kotlin, none in Java and C. An Objective-C
    # method is no function to the scan, so it is not listed.
    assert forwarders == {
        "send": (ForwardedParameter("evt", 0, "evt", (), object_argument=True),),
        "plain": (ForwardedParameter("evt", 0, None, (), object_argument=True),),
        "renamed": (ForwardedParameter("evt", 0, "with", (), object_argument=True),),
        "sendK": (ForwardedParameter("evt", 0, "evt", (), object_argument=True),),
        "sendJ": (ForwardedParameter("evt", 0, None, (), object_argument=True),),
        "cfun": (ForwardedParameter("evt", 0, None, (), object_argument=True),),
    }
    # `object_arg` reads the argument only where it is written without a label.
    names = {
        (call.origin.snippet, None if call.read.name is None else call.read.name.value.text)
        for call in found.calls
        if call.origin.snippet != "logObj"
    }
    assert names == {("send", None), ("plain", "y"), ("sendK", "y"), ("sendK", None)}
    # So the row of a function whose callers may label it says which calls a
    # call spec for it will not read.
    rows = {
        line.split()[0]: line
        for line in render_listing(found, config=None).splitlines()
        if " forwards " in line
    }
    note = "as the object argument (object_arg does not read an argument labelled {})  "
    assert note.format("evt") in rows["send"]
    assert note.format("with") in rows["renamed"]
    assert note.format("evt") in rows["sendK"]
    for function in ("plain", "sendJ", "cfun"):
        assert "as the object argument  " in rows[function]
        assert "labelled" not in rows[function]


@pytest.mark.parametrize(
    ("language", "argument", "name"),
    [
        ("ts", '"rate_" + 0.25', "rate_0.25"),
        ("java", '"v" + 1.5', "v1.5"),
        ("kotlin", '"v" + 1.5', "v1.5"),
        ("ts", "`v${1.5}`", "v1.5"),
        ("swift", '"v\\(2.75)"', "v2.75"),
    ],
)
def test_a_short_decimal_fraction_is_joined_as_written(
    language: str, argument: str, name: str
) -> None:
    """``1.5`` prints as ``1.5`` everywhere: only a trailing zero or an exponent form differs."""
    value = _read_both_ways(language, argument, _CONSTANTS)
    assert (value.kind, value.text) == ("text", name)


@pytest.mark.parametrize("number", ["0.0001", "12345678.5", "1.50", "0.1234567890123"])
def test_a_fraction_a_runtime_may_print_otherwise_is_not_joined(number: str) -> None:
    value = _read_both_ways("java", f'"v" + {number}', _CONSTANTS)
    assert value.kind == "dynamic" or value.interpolated
