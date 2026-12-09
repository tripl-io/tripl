"""Call shapes the finder must see as one call, and shapes it must not take for one.

Every sample is SYNTHETIC: made-up wrappers and event names, written to hold
the finder to the syntax each language allows around a tracking call.
"""

from __future__ import annotations

from tripl_cli.check.calls import Call, find_calls
from tripl_cli.check.lexer import tokenize


def _calls(language: str, source: str) -> list[Call]:
    return find_calls(tokenize(source, language), language, source)


def _texts(call: Call) -> list[str]:
    return [" ".join(token.text for token in arg.tokens) for arg in call.args]


# --- Objective-C: a ternary in a message argument --------------------------------------------
def test_an_objc_ternary_over_identifiers_keeps_the_selector() -> None:
    source = "[Analytics logEvent:isNew ? kA : kB];\n"
    [call] = _calls("objc", source)
    assert call.selector == "logEvent:"
    assert _texts(call) == ["isNew ? kA : kB"]


def test_an_objc_ternary_before_the_next_part_ends_at_that_part() -> None:
    source = "[Analytics logEvent:isNew ? kA : kB withProps:props];\n"
    [call] = _calls("objc", source)
    assert call.selector == "logEvent:withProps:"
    assert _texts(call) == ["isNew ? kA : kB", "props"]


def test_objc_ternaries_with_literals_and_parentheses_read_as_before() -> None:
    for source in (
        '[Analytics logEvent:x ? @"a" : @"b"];\n',
        "[Analytics logEvent:(isNew ? kA : kB)];\n",
        "[Analytics logEvent:a ? b : c ? d : e];\n",
    ):
        [call] = _calls("objc", source)
        assert call.selector == "logEvent:", source


# --- explicit type arguments: `track<T>(…)` ------------------------------------------------
def test_a_ts_call_with_type_arguments_is_found() -> None:
    source = (
        'analytics.logEvent<Props>("bogus_event", {a: 1});\n'
        'analytics.logEvent<Map<string, Item[]>>("nested", {});\n'
        'analytics.logEvent<{ a: number } | Other>("object_type", {});\n'
        'analytics.logEvent("good", {});\n'
    )
    calls = [call for call in _calls("ts", source) if call.callee == "analytics.logEvent"]
    assert [_texts(call)[0] for call in calls] == [
        '"bogus_event"',
        '"nested"',
        '"object_type"',
        '"good"',
    ]


def test_a_kotlin_call_with_type_arguments_is_found() -> None:
    source = 'analytics.logEvent<Props>("bogus_event")\nanalytics.logEvent<List<String?>>("n")\n'
    calls = _calls("kotlin", source)
    assert [(call.callee, _texts(call)) for call in calls] == [
        ("analytics.logEvent", ['"bogus_event"']),
        ("analytics.logEvent", ['"n"']),
    ]


def test_a_comparison_is_not_read_as_type_arguments() -> None:
    source = "if (a < b && c > (d)) { x(); }\nconst y = a < b ? c : (d);\n"
    assert [call.callee for call in _calls("ts", source)] == ["x"]


def test_a_generic_ts_method_definition_is_still_no_call() -> None:
    source = (
        "class A {\n"
        "  track<K extends keyof E>(name: K, props: E[K]): void { send(name); }\n"
        "  other<T>(x: T) { }\n"
        "}\n"
    )
    assert [call.callee for call in _calls("ts", source)] == ["send"]


# --- optional calls: `f?.(…)` and `f?(…)` ---------------------------------------------------
def test_a_ts_optional_call_is_found() -> None:
    source = (
        'window.analytics?.logEvent?.("bogus_event");\n'
        "globalThis.__triplRecord?.({ event: 1 });\n"
        'window.analytics.logEvent("ok_event");\n'
    )
    calls = _calls("ts", source)
    assert [(call.callee, _texts(call)) for call in calls] == [
        ("window.analytics.logEvent", ['"bogus_event"']),
        ("globalThis.__triplRecord", ["{ event : 1 }"]),
        ("window.analytics.logEvent", ['"ok_event"']),
    ]


def test_a_swift_optional_closure_call_is_found() -> None:
    source = 'analytics.track?("signup")\nanalytics.track("ok")\n'
    calls = _calls("swift", source)
    assert [(call.callee, _texts(call)) for call in calls] == [
        ("analytics.track", ['"signup"']),
        ("analytics.track", ['"ok"']),
    ]


def test_a_swift_ternary_is_no_optional_call() -> None:
    source = 'let x = flag ? (a) : b\nlet y = flag ?("a") : "b"\n'
    assert _calls("swift", source) == []


# --- TypeScript: a call after an operator in a ternary branch -------------------------------
def test_a_ts_ternary_branch_call_after_an_operator_is_found() -> None:
    source = (
        "export const f = (ok: boolean, on: boolean) =>\n"
        '  ok ? on && analytics.logEvent("a") : null;\n'
        'const g = ok ? "x" + analytics.track("b") : null;\n'
        'const h = ok ? a || track("c") : null;\n'
        'const i = ok ? (x as Y).y ?? analytics.track("d") : null;\n'
    )
    assert [_texts(call) for call in _calls("ts", source)] == [
        ['"a"'],
        ['"b"'],
        ['"c"'],
        ['"d"'],
    ]


def test_a_ts_method_definition_after_a_member_is_still_no_call() -> None:
    source = (
        "class A {\n"
        "  x = ok ? 1 : 2\n"
        "  name(): string { return 'a'; }\n"
        "  label?: string\n"
        "  @dec() async other(a: number): Promise<string> { return 'b'; }\n"
        "}\n"
        "const o = { a: b ? c : d, m(): string { return 'c'; } };\n"
    )
    assert [call.callee for call in _calls("ts", source)] == ["dec"]


# --- Swift: enum cases and case patterns ----------------------------------------------------
def test_swift_enum_cases_and_case_patterns_are_no_calls() -> None:
    source = (
        "enum Tracked {\n"
        "  case event(String)\n"
        "  indirect case nested(Tracked), other(Int)\n"
        "}\n"
        "func name(_ t: Tracked) -> String {\n"
        "  switch t {\n"
        "  case .event(let name): return name\n"
        '  case .nested(let inner), .other(let inner): return ""\n'
        '  default: return ""\n'
        "  }\n"
        "}\n"
        "if case .event(let n) = t { print(n) }\n"
        "if case let .event(n) = t { print(n) }\n"
        "guard case var .event(n) = t else { return }\n"
        'Analytics.send(.event("trial_started"))\n'
        'func make() -> Tracked { return .event("made") }\n'
    )
    assert [(call.callee, _texts(call)) for call in _calls("swift", source)] == [
        ("print", ["n"]),
        ("print", ["n"]),
        ("Analytics.send", ['. event ( "trial_started" )']),
        ("event", ['"trial_started"']),
        ("event", ['"made"']),
    ]
