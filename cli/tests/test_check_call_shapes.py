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
