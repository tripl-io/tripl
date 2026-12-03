"""A parameter or a local hides a file-scope constant of its name, in its file or another.

Each fixture is SYNTHETIC: a wrapper whose parameter, or a local set to
something the scan cannot read, shares its name with a file-scope constant
somewhere in the repository. The call sends what the caller passed, so its
value is dynamic, never that constant.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from tripl_cli.check import yamlish
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.scan import scan

CONFIG = """
project: demo
event_types:
  event:
    calls: [{function: "analytics.track", positional: [name]}]
"""


def _repo(root: Path, files: dict[str, str]) -> CheckConfig:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return parse(yamlish.loads(textwrap.dedent(CONFIG)), path=None, base=root)


def _names(config: CheckConfig) -> dict[tuple[str, int], str | None]:
    return {(item.origin.path, item.origin.line): item.name for item in scan(config).items}


def test_a_parameter_hides_a_constant_another_file_declares(tmp_path: Path) -> None:
    config = _repo(
        tmp_path,
        {
            "src/Constants.swift": 'let name = "onboarding_done"\n',
            "src/Paywall.swift": """
                func show(name: String) { analytics.track(name) }
                func shown() { analytics.track(name) }
            """,
            "web/consts.ts": 'export const eventName = "app_ready"\n',
            "web/track.ts": """
                function trackEvent(eventName: string) { analytics.track(eventName) }
                analytics.track(eventName)
            """,
        },
    )
    names = _names(config)
    assert names[("src/Paywall.swift", 1)] is None
    assert names[("web/track.ts", 1)] is None
    # Where nothing binds the name, it is still the constant.
    assert names[("src/Paywall.swift", 2)] == "onboarding_done"
    assert names[("web/track.ts", 2)] == "app_ready"


def test_every_kind_of_binding_hides_a_constant_of_its_name(tmp_path: Path) -> None:
    config = _repo(
        tmp_path,
        {
            "web/a.ts": """
                const screen = "global_screen"
                function f(screen: string) { analytics.track(screen) }
                const g = (screen) => analytics.track(screen)
                function h() { const screen = getIt(); analytics.track(screen) }
                function l(xs: string[]) { for (const screen of xs) { analytics.track(screen) } }
                function c() { try { go() } catch (screen) { analytics.track(screen) } }
                function d({ screen }: P) { analytics.track(screen) }
                items.forEach(function (screen) { analytics.track(screen) })
                function r(flag: boolean) { let screen = "a"; if (flag) { screen = "b" }
                  analytics.track(screen) }
                function ok() { analytics.track(screen) }
            """,
            "ios/A.swift": """
                let screen = "global_screen"
                func show(screen: String) { analytics.track(screen) }
                let c = { screen in analytics.track(screen) }
                func a(xs: [String]) { for screen in xs { analytics.track(screen) } }
                func b(x: String?) { if let screen = x { analytics.track(screen) } }
                func g(x: String?) { guard let screen = x else { return }; analytics.track(screen) }
                func ok() { analytics.track(screen) }
            """,
            "app/A.kt": """
                private const val screen = "global_screen"
                fun show(screen: String) { analytics.track(screen) }
                val l = { screen: String -> analytics.track(screen) }
                fun a(xs: List<String>) { for (screen in xs) { analytics.track(screen) } }
                fun b() { when (val screen = get()) { else -> analytics.track(screen) } }
                fun v() { val screen = computeScreen(); analytics.track(screen) }
                fun w(x: String) { when (x) { screen -> analytics.track(screen) } }
                fun ok() { analytics.track(screen) }
            """,
        },
    )
    names = _names(config)
    constants = {at for at, name in names.items() if name is not None}
    assert constants == {("web/a.ts", 11), ("ios/A.swift", 7), ("app/A.kt", 7), ("app/A.kt", 8)}
    assert {names[at] for at in constants} == {"global_screen"}
    assert len(names) == 9 + 6 + 7


def test_a_function_with_no_braced_body_hides_nothing_past_it(tmp_path: Path) -> None:
    """An expression body, an overload signature or a requirement ends where it ends.

    Its parameter hides the constant inside the expression at most, never in
    the functions after it.
    """
    config = _repo(
        tmp_path,
        {
            "app/A.kt": """
                private const val screen = "home_open"
                fun pick(screen: String) = analytics.track(screen)
                interface Picker { fun pick(screen: String) }
                fun show() { analytics.track(screen) }
            """,
            "web/a.ts": """
                const screen = "home_open"
                function pick(screen: string): void;
                function pick(x: any): void { analytics.track(x) }
                function show() { analytics.track(screen) }
            """,
            "ios/A.swift": """
                let screen = "home_open"
                protocol Picker { func pick(screen: String) }
                func pick(screen: String) throws -> Int { analytics.track(screen); return 1 }
                func show() { analytics.track(screen) }
            """,
            "app/B.java": """
                class B {
                  static final String LIMIT = "limit_hit";
                  interface I { void pick(String LIMIT); }
                  void f(String LIMIT) throws Exception { analytics.track(LIMIT); }
                  void g() { analytics.track(LIMIT); }
                }
            """,
        },
    )
    names = _names(config)
    assert names[("app/A.kt", 2)] is None
    assert names[("app/A.kt", 4)] == "home_open"
    assert names[("web/a.ts", 3)] is None
    assert names[("web/a.ts", 4)] == "home_open"
    assert names[("ios/A.swift", 3)] is None
    assert names[("ios/A.swift", 4)] == "home_open"
    assert names[("app/B.java", 4)] is None
    assert names[("app/B.java", 5)] == "limit_hit"


def test_a_java_comparison_declares_nothing(tmp_path: Path) -> None:
    """``n > LIMIT`` compares; ``List<String> LIMIT`` and ``String[] LIMIT`` declare."""
    config = _repo(
        tmp_path,
        {
            "app/A.java": """
                class A {
                  static final String LIMIT = "limit_hit";
                  void f(int n) { if (n > LIMIT) { analytics.track(LIMIT); } }
                  boolean g(int n) { analytics.track(LIMIT); return n > LIMIT; }
                  void h(int a) { boolean z = a < 1 ? a > LIMIT : false; analytics.track(LIMIT); }
                  void k() { List<String> LIMIT = load(); analytics.track(LIMIT); }
                  void m() { String[] LIMIT = load(); analytics.track(LIMIT); }
                }
            """,
        },
    )
    names = _names(config)
    assert [names[("app/A.java", line)] for line in (3, 4, 5, 6, 7)] == [
        "limit_hit",
        "limit_hit",
        "limit_hit",
        None,
        None,
    ]


def test_a_kotlin_let_call_declares_nothing(tmp_path: Path) -> None:
    """``user?.let { … }`` calls ``let``: Kotlin declares a local with ``val`` or ``var`` only."""
    config = _repo(
        tmp_path,
        {
            "app/A.kt": """
                private const val SCREEN = "home_open"
                fun f(user: User?) {
                  user?.let { analytics.track(SCREEN) }
                  user.let { analytics.track(SCREEN) }
                  analytics.track(SCREEN)
                }
            """,
        },
    )
    names = _names(config)
    assert [names[("app/A.kt", line)] for line in (3, 4, 5)] == ["home_open"] * 3


def test_a_destructuring_binds_its_names_not_its_keys_or_defaults(tmp_path: Path) -> None:
    """``{ key: name = fallback }`` binds ``name``: neither the key nor the default is bound."""
    config = _repo(
        tmp_path,
        {
            "web/c.ts": 'export const homeScreen = "home_screen"\n',
            "web/a.tsx": """
                export function Header({ screen = homeScreen }: Props) {
                  analytics.track(homeScreen)
                }
                export function Footer({ homeScreen: label, list: [first = homeScreen] }: P) {
                  analytics.track(homeScreen)
                }
                function f(o: Options) {
                  const { homeScreen: renamed, nested: { homeScreen: deeper } } = o;
                  const { other = homeScreen } = o;
                  analytics.track(homeScreen)
                }
                function g(o: Options) {
                  const { homeScreen } = o;
                  analytics.track(homeScreen)
                }
                const h = ({ homeScreen: label }: P) => analytics.track(homeScreen)
                const k = ({ label: homeScreen }: P) => analytics.track(homeScreen)
            """,
        },
    )
    names = _names(config)
    assert [names[("web/a.tsx", line)] for line in (2, 5, 10, 14, 16, 17)] == [
        "home_screen",
        "home_screen",
        "home_screen",
        None,
        "home_screen",
        None,
    ]


def test_a_body_with_no_braces_ends_with_its_line(tmp_path: Path) -> None:
    """An arrow's expression body or a loop's one statement holds its binding to that line.

    With no semicolon to end it, the arrow's parameter, a function type's
    parameter or the loop's variable hides the constant on the next line no more.
    """
    config = _repo(
        tmp_path,
        {
            "web/c.ts": 'export const screen = "home_screen"\n',
            "web/a.ts": """
                const fmt = (screen: string) => screen.trim()
                analytics.track(screen)
                export function Home() {
                  const go = (screen: string) => navigate(screen)
                  useEffect(() => { analytics.track(screen) }, [])
                }
                type Handler = (screen: string) => void
                analytics.track(screen)
                const both = (screen: string) =>
                  analytics.track(screen)
                function f(xs: string[]) {
                  for (const screen of xs) log(screen)
                  analytics.track(screen)
                }
            """,
            "app/C.kt": 'const val STEP = "kt_step"\n',
            "app/A.kt": """
                fun f(steps: List<String>) {
                  for (STEP in steps) analytics.track(STEP)
                  analytics.track(STEP)
                }
            """,
        },
    )
    names = _names(config)
    assert [names[("web/a.ts", line)] for line in (2, 5, 8, 10, 13)] == [
        "home_screen",
        "home_screen",
        "home_screen",
        None,
        "home_screen",
    ]
    assert names[("app/A.kt", 2)] is None
    assert names[("app/A.kt", 3)] == "kt_step"


def test_a_kotlin_constructor_property_hides_a_constant_in_its_class_only(
    tmp_path: Path,
) -> None:
    """``class X(val name: …)`` binds ``name`` in the class's body, not after the class."""
    config = _repo(
        tmp_path,
        {
            "app/C.kt": 'const val screenName = "kt_screen"\n',
            "app/A.kt": """
                class HomeViewModel(private val screenName: String) : ViewModel() {
                  fun shown() { analytics.track(screenName) }
                }
                object Other { fun opened() { analytics.track(screenName) } }
                data class Ev(val screenName: String)
                fun later() { analytics.track(screenName) }
                class Holder<T>(var screenName: T) : Base(), Marker
                fun last() { analytics.track(screenName) }
                fun w() { when (val screenName = get()) { else -> analytics.track(screenName) } }
            """,
        },
    )
    names = _names(config)
    assert [names[("app/A.kt", line)] for line in (2, 4, 6, 8, 9)] == [
        None,
        "kt_screen",
        "kt_screen",
        "kt_screen",
        None,
    ]


def test_a_swift_condition_or_loop_binding_hides_a_constant_in_its_body_only(
    tmp_path: Path,
) -> None:
    """``if let``, ``while let``, ``if case let``, ``for … in`` and a ``case``'s ``let``.

    Each binds its name in the statement's body (or up to the next ``case``),
    never in what follows it; a ``guard let`` binds to the end of the block.
    """
    config = _repo(
        tmp_path,
        {
            "ios/C.swift": 'let step = "g_step"\n',
            "ios/A.swift": """
                func a() { if let step = current { analytics.track(step) }
                  analytics.track(step) }
                func b() { while let step = it.next() { analytics.track(step) }
                  analytics.track(step) }
                func c() { if case let .some(step) = opt { analytics.track(step) }
                  analytics.track(step) }
                func d(steps: [String]) { for step in steps { analytics.track(step) }
                  analytics.track(step) }
                func e() { if case .some(let step) = opt, ok { analytics.track(step) }
                  analytics.track(step) }
                func f(x: E) { switch x {
                  case .a(let step): analytics.track(step)
                  case .b: analytics.track(step)
                  }
                  analytics.track(step) }
                func g() { guard let step = current else { return }
                  analytics.track(step) }
            """,
        },
    )
    names = _names(config)
    lines = [line for line in range(1, 20) if ("ios/A.swift", line) in names]
    assert {line: names[("ios/A.swift", line)] for line in lines} == {
        1: None,
        2: "g_step",
        3: None,
        4: "g_step",
        5: None,
        6: "g_step",
        7: None,
        8: "g_step",
        9: None,
        10: "g_step",
        12: None,
        13: "g_step",
        15: "g_step",
        17: None,
    }
