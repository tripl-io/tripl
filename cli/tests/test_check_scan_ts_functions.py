"""TypeScript and JavaScript functions that return a constant, read where they are called."""

from __future__ import annotations

import textwrap
import time

import pytest

from tripl_cli.check.lexer import tokenize
from tripl_cli.check.symbols import SymbolIndex
from tripl_cli.check.values import Evaluator, Value


def _read(source: str, argument: str) -> Value:
    """``argument`` read against the functions ``source`` declares, plain and with ``--list``."""
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(textwrap.dedent(source), "ts"), "ts")
    tokens = tokenize(argument, "ts")
    plain = Evaluator(symbols, "ts").evaluate(tokens)
    listed = Evaluator(symbols, "ts", explain=True).evaluate(tokens)
    assert (plain, plain.text, plain.choices) == (listed, listed.text, listed.choices)
    return listed


@pytest.mark.parametrize(
    ("source", "argument", "expected"),
    [
        # A plain JavaScript function, and a TypeScript one with no return type.
        ('function screenName() {\n  return "home";\n}\n', "screenName()", ("home",)),
        (
            'function pick(flag) {\n  if (flag) {\n    return "a";\n  }\n  return "b";\n}\n',
            "pick(x)",
            ("a", "b"),
        ),
        ('export function name(x: number) { return "n" }\n', "name(1)", ("n",)),
        # Class methods, static or not, annotated or not, called on anything.
        (
            'class Screens {\n  static home() {\n    return "home";\n  }\n}\n',
            "Screens.home()",
            ("home",),
        ),
        (
            'class Paywall {\n  private label(): string {\n    return "paywall";\n  }\n}\n',
            "this.label()",
            ("paywall",),
        ),
        # An object literal's methods.
        (
            'const screens = {\n  a() { return "a" },\n  b() { return "b" },\n};\n',
            "screens.b()",
            ("b",),
        ),
        # A `const` arrow function or function expression.
        ('const eventName = () => "opened";\n', "eventName()", ("opened",)),
        ('const eventName = (): string => "opened"\n', "eventName()", ("opened",)),
        ('const eventName = id => "opened"\n', "eventName(id)", ("opened",)),
        ('const eventName = () => {\n  return "opened";\n};\n', "eventName()", ("opened",)),
        ('const eventName = function () {\n  return "opened";\n};\n', "eventName()", ("opened",)),
        ('const eventName = function named() { return "opened" }\n', "eventName()", ("opened",)),
        # Type parameters, nested ones too.
        ('class A {\n  f<T>(x: T): string { return "a" }\n}\n', "b.f(1)", ("a",)),
        ('function h<T extends Array<string>>(): string { return "h" }\n', "h()", ("h",)),
        # Overload signatures and a `declare` leave the call to the body.
        (
            "function f(x: string): string;\nfunction f(x: number): string;\n"
            'function f(x: any): string { return "a" }\n',
            "f(1)",
            ("a",),
        ),
        ('declare function g(): string;\nfunction g(): string { return "g" }\n', "g()", ("g",)),
        (
            "abstract class A {\n  abstract label(): string;\n}\nclass B extends A {\n"
            '  label(): string { return "b" }\n}\n',
            "b.label()",
            ("b",),
        ),
        # A function expression's own name is seen only inside it.
        (
            'function label(): string { return "a" }\n'
            "const other = function label() { return x };\n",
            "label()",
            ("a",),
        ),
    ],
)
def test_a_typescript_function_returning_a_constant_is_read(
    source: str, argument: str, expected: tuple[str, ...]
) -> None:
    value = _read(source, argument)
    if len(expected) == 1:
        assert (value.kind, value.text) == ("text", expected[0])
    else:
        assert (value.kind, value.choices) == ("choices", expected)


@pytest.mark.parametrize(
    ("source", "argument"),
    [
        # It may also return nothing: it falls off its end.
        ('function name(flag) {\n  if (flag) {\n    return "a";\n  }\n}\n', "name(x)"),
        # A return that is no literal.
        ('function name(id) {\n  return "a_" + id;\n}\n', "name(x)"),
        ("function name() {\n  return other;\n}\n", "name()"),
        # A nested function's return is not this function's.
        ('function name() {\n  items.forEach(() => { return "a" });\n  return "b";\n}\n', "name()"),
        (
            'function name() {\n  const f = function () { return "a" };\n  return "b";\n}\n',
            "name()",
        ),
        # An async function returns a promise, a generator an iterator.
        ('async function name() {\n  return "a";\n}\n', "name()"),
        ('class A {\n  async label() {\n    return "a";\n  }\n}\n', "a.label()"),
        ('const name = async () => "a";\n', "name()"),
        ('const name = function* () { yield "a" };\n', "name()"),
        # A return type that is no string.
        ("function name(): number {\n  return 1;\n}\n", "name()"),
        ("const name = (): Promise<string> => fetchName();\n", "name()"),
        # An arrow body that goes on past its literal.
        ('const name = (id) => "a_" + id;\n', "name(x)"),
        ('const name = () => "a" as Name;\n', "name()"),
        # `let` and `var` may be set to another function before the call.
        ('let name = () => "a";\n', "name()"),
        ('var name = function () { return "a" };\n', "name()"),
        # A getter is read as a property, never called.
        ('class A {\n  get label() {\n    return "a";\n  }\n}\n', "a.label()"),
        # Two functions of one name: which one is called is unknown.
        (
            'class A {\n  label() { return "a" }\n}\n'
            "class B {\n  label() { return compute() }\n}\n",
            "b.label()",
        ),
        (
            'function name(): string { return "a" }\nclass B {\n  name(): number { return 1 }\n}\n',
            "name()",
        ),
        # A method every value has: the call is most likely the built-in one.
        ('class A {\n  toString() { return "A" }\n}\n', "err.toString()"),
        ('class A {\n  valueOf(): string { return "A" }\n}\n', "x.valueOf()"),
    ],
)
def test_a_typescript_function_that_may_return_something_else_stays_dynamic(
    source: str, argument: str
) -> None:
    value = _read(source, argument)
    assert (value.kind, value.reason) == ("dynamic", "function")


def test_statements_that_take_a_block_are_no_methods() -> None:
    """``if (…) {``, ``while (…) {``, ``catch (e) {``: none of them is a function named so."""
    source = """
        function run(flag) {
          if (flag) { return "a"; }
          while (more()) { step(); }
          try { go(); } catch (e) { return "c"; }
          return "b";
        }
        """
    symbols = SymbolIndex()
    symbols.index_tokens(tokenize(textwrap.dedent(source), "ts"), "ts")
    assert set(symbols.functions) == {("ts", "run")}
    assert _read(source, "run(x)").choices == ("a", "c", "b")


@pytest.mark.parametrize(
    "line",
    [
        "  for (let i = 0; i < n; i++) { a(i) }\n",
        "  if (q) { x = 1; i < n; }\n",
    ],
)
def test_a_comparison_after_a_statement_costs_no_scan_of_the_file(line: str) -> None:
    """``i < n`` looks like a name with type parameters; telling them apart stays local.

    Before, each one scanned on to the next ``>``, or to the end of the file,
    so a file of loops took time growing with the square of its length.
    """
    tokens = tokenize("function g() {\n" + line * 3000 + '  return "g";\n}\n', "ts")
    symbols = SymbolIndex()
    started = time.perf_counter()
    symbols.index_tokens(tokens, "ts")
    assert time.perf_counter() - started < 3.0
    assert set(symbols.functions) == {("ts", "g")}


@pytest.mark.parametrize(
    ("source", "argument"),
    [
        # A `return` that goes on past its literal.
        (
            'function name(flag, key) {\n  if (flag) return "ab"[key];\n  return "home";\n}\n',
            "name(a, b)",
        ),
        (
            'function name(flag) {\n  if (flag) return "a" && other;\n  return "home";\n}\n',
            "name(a)",
        ),
        # A method declared inside the body returns for itself.
        (
            'function label() {\n  const helper = { inner() { return "internal"; } };\n'
            '  return "home";\n}\n',
            "label()",
        ),
        # A generator, a reassignable binding and an async one-parameter arrow
        # make a namesake's call dynamic rather than read as the namesake's value.
        ('const label = () => "home";\nfunction* label() { yield "a" }\n', "label()"),
        ('const label = () => "home";\nlet label = () => computeName();\n', "label()"),
        ('const label = () => "home";\nvar label = () => "other";\n', "label()"),
        (
            'function label(): string { return "home" }\nconst label = async x => "other";\n',
            "label()",
        ),
    ],
)
def test_functions_whose_returns_are_not_all_literals_stay_dynamic(
    source: str, argument: str
) -> None:
    assert _read(source, argument).kind == "dynamic"


@pytest.mark.parametrize(
    "returns", ["string | undefined", "string[]", "String | null", "string & {}"]
)
def test_a_const_arrow_returning_more_than_a_string_hides_another_function(returns: str) -> None:
    """A call of ``eventName`` may be the arrow's: not the method's strings."""
    source = (
        'class Paywall {\n  eventName(): string {\n    return "paywall_shown";\n  }\n}\n'
        f"const eventName = (): {returns} => currentScreen?.event;\n"
    )
    value = _read(source, "eventName()")
    assert value.kind == "dynamic"


@pytest.mark.parametrize(
    "inner",
    [
        'steps.forEach(function (step) { if (!step) { return "skip"; } });',
        'const g = () => { return "skip"; };',
        'const g = (s: string): string => { return "skip"; };',
        'const o = { m() { return "skip"; }, n(): string { return "skip"; } };',
        'class Inner { m<T>(x: T): string { return "skip"; } }',
    ],
)
def test_an_annotated_function_reads_only_its_own_returns(inner: str) -> None:
    source = (
        "export function onboardingEvent(steps: string[]): string {\n"
        f"  {inner}\n"
        '  if (steps.length === 0) { return "empty"; }\n'
        '  return "onboarding_done";\n'
        "}\n"
    )
    value = _read(source, "onboardingEvent(steps)")
    assert value.choices == ("empty", "onboarding_done")
