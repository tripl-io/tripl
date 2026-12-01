"""Switch expressions, fallbacks, and conditionals inside a concatenation or a format."""

from __future__ import annotations

import pytest

from .test_check_scan_choices import _read


@pytest.mark.parametrize(
    ("language", "body", "choices"),
    [
        # Java's arrow-form switch expression.
        (
            "java",
            """
            track(switch (source) {
                case PUSH -> "push";
                case LINK, SHARE -> Events.B;
                default -> { yield "other"; }
            });
            """,
            ("push", "b", "other"),
        ),
        # A branch that only throws yields no value.
        (
            "java",
            'track(switch (s) { case A -> "a"; default -> throw new IllegalStateException(); });',
            ("a",),
        ),
        # Swift's switch expression, `@unknown default` included.
        (
            "swift",
            'track(switch source { case .push: "push" case .link, .share: Events.b default: "o" })',
            ("push", "b", "o"),
        ),
        (
            "swift",
            'track(switch s { case .a: "a" @unknown default: "z" })',
            ("a", "z"),
        ),
        (
            "swift",
            'track(switch s { case let .named(x) where x > 1: "a" default: "b" })',
            ("a", "b"),
        ),
        # Kotlin's `?:` and Swift's `??` over constants, chained too.
        ("kotlin", 'track(Events.A ?: "fallback")', ("a", "fallback")),
        ("kotlin", 'track(Events.A ?: Events.B ?: "c")', ("a", "b", "c")),
        ("swift", 'track(Events.a ?? "fallback")', ("a", "fallback")),
        ("swift", "track(Events.a ?? Events.b)", ("a", "b")),
        # A conditional as an operand of a concatenation: one value per combination.
        ("kotlin", 'track("open_" + (if (push) "push" else "link"))', ("open_push", "open_link")),
        (
            "java",
            'track("open_" + (push ? "push" : "link") + "_shown");',
            ("open_push_shown", "open_link_shown"),
        ),
        (
            "ts",
            'track((a ? "x" : "y") + "_" + (b ? Events.A : Events.B))',
            ("x_a", "x_b", "y_a", "y_b"),
        ),
        # With a part the scan cannot read, each value keeps its `${…}` token.
        (
            "java",
            'track("open_" + (push ? "push" : "link") + id);',
            ("open_push${id}", "open_link${id}"),
        ),
        # And as an argument of a format.
        (
            "kotlin",
            'track("open_%s".format(if (push) "push" else "link"))',
            ("open_push", "open_link"),
        ),
        (
            "java",
            'track(String.format("%s_%s", a ? "x" : "y", b ? "1" : "2"));',
            ("x_1", "x_2", "y_1", "y_2"),
        ),
        (
            "swift",
            'track(String(format: "open_%@", push ? "push" : "link"))',
            ("open_push", "open_link"),
        ),
    ],
)
def test_more_choices_over_constants_are_read(
    language: str, body: str, choices: tuple[str, ...]
) -> None:
    value = _read(language, body)
    if len(choices) == 1:
        assert (value.kind, value.text) == ("text", choices[0])
    else:
        assert (value.kind, value.choices) == ("choices", choices)


@pytest.mark.parametrize(
    ("language", "body"),
    [
        # A branch or a side that is no constant.
        ("java", 'track(switch (s) { case A -> "a"; default -> name; });'),
        ("java", 'track(switch (s) { case A -> { log(); yield "a"; } default -> "b"; });'),
        ("swift", 'track(switch s { case .a: "a" default: name })'),
        ("swift", 'track(switch s { case .a: "a" default: fatalError() })'),
        ("kotlin", 'track(name ?: "fallback")'),
        ("kotlin", "track(Events.A ?: return)"),
        ("swift", 'track(name ?? "fallback")'),
        # Java's colon form falls through: not read.
        ("java", 'track(switch (s) { case A: yield "a"; default: yield "b"; });'),
        # A TypeScript or Objective-C switch is a statement, not a value.
        ("objc", '[tracker track:flag ?: @"z"];'),
    ],
)
def test_a_choice_with_a_part_that_is_no_constant_stays_dynamic(language: str, body: str) -> None:
    value = _read(language, body)
    assert (value.kind, value.reason) == ("dynamic", "conditional")


def test_a_lambda_with_a_fallback_body_is_no_choice() -> None:
    value = _read("kotlin", 'track({ x: String? -> x ?: "a" })')
    assert value.kind == "dynamic"
    assert value.reason != ""


_SIX = " + ".join(f'(c{n} ? "a{n}" : "b{n}")' for n in range(6))


@pytest.mark.parametrize(
    ("language", "body", "reason"),
    [
        # 2^6 = 64 combinations: more than a call is checked for.
        ("java", f'track("e_" + {_SIX});', "concatenation"),
        (
            "java",
            'track(String.format("%s%s%s%s%s%s", '
            + ", ".join(f'c{n} ? "a{n}" : "b{n}"' for n in range(6))
            + "));",
            "format",
        ),
        # One choice used twice is one value, not every pair: left unread.
        ("java", 'track(String.format("%1$s_%1$s", a ? "x" : "y"));', "format"),
    ],
)
def test_more_combinations_than_a_call_is_checked_for_stay_dynamic(
    language: str, body: str, reason: str
) -> None:
    value = _read(language, body)
    assert (value.kind, value.reason) == ("dynamic", reason)


@pytest.mark.parametrize(
    ("language", "body"),
    [
        # A number among the choices before any literal may be a sum.
        ("java", 'track((a ? 1 : 2) + 3 + "x");'),
        # A printf integer conversion takes no text.
        ("kotlin", 'track("e_%d".format(if (a) "x" else "y"))'),
    ],
)
def test_choices_that_may_be_numbers_or_misprinted_stay_dynamic(language: str, body: str) -> None:
    assert _read(language, body).kind == "dynamic"
