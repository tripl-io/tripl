"""TypeScript and JavaScript functions that return a constant, read where they are called."""

from __future__ import annotations

import textwrap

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
