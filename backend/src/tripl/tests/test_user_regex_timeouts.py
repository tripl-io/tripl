"""User-written regular expressions run with a time bound at every place they run.

``^(a|aa)+$`` against sixty ``a`` and a ``!`` is exponential for a backtracking
engine: Python's ``re`` would spend hours on it while holding the GIL, which
stalls a whole API process or Celery worker. Each test below hands one sink
such a pattern and asserts that it comes back well inside a few seconds, with
the outcome that sink documents, and that ordinary patterns judge exactly as
they did under ``re``.

Every name here is synthetic.
"""

from __future__ import annotations

import logging
import math
import re
import time
import uuid
from collections.abc import Callable

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from tripl.core import safe_regex
from tripl.core.adapters.base import ColumnInfo, FieldContractExpectation
from tripl.core.adapters.synthetic import SyntheticAdapter
from tripl.core.analyzers._event_generator_merge import group_rule_guard
from tripl.core.analyzers.cardinality import BreakdownAnalysis, CardinalityResult
from tripl.core.analyzers.event_generator import apply_event_group_rules
from tripl.core.analyzers.event_plan import plan_events
from tripl.core.analyzers.name_rules import compile_rule
from tripl.core.plan_validation import (
    PlanEvent,
    PlanEventType,
    PlanField,
    PlanSnapshot,
    ValidationItem,
    check_field_contract,
    check_item,
    check_template_value,
    resolve_item,
)
from tripl.core.property_schema import PropertySchemaError, validate_property_schema
from tripl.schemas.field_definition import FieldDefinitionCreate, FieldDefinitionUpdate
from tripl.schemas.scan_config import EventGroupCondition, validate_prerelease_pattern
from tripl.services.search_service import _name_format_regex, _parse_event_name
from tripl.services.version_activation import (
    compile_prerelease_pattern,
    is_prerelease_version,
    released_versions,
)

#: Exponential under backtracking: every split of the run of ``a`` into ``a``
#: and ``aa`` is tried before the ``!`` fails the anchor.
CATASTROPHIC = r"^(a|aa)+$"
STALLING_VALUE = "a" * 60 + "!"

#: Far above the per-match timeout and far below what ``re`` would take.
BOUND_SECONDS = 5.0


def _timed[T](call: Callable[[], T]) -> tuple[T, float]:
    started = time.perf_counter()
    result = call()
    return result, time.perf_counter() - started


# ---------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------

# Anchors, inline flags, Unicode classes, lookarounds, named groups and
# backreferences: what saved patterns use, each judged as ``re`` judges it.
ORDINARY_CASES: list[tuple[str, str]] = [
    (r"\d{3}", "abc123def"),
    (r"\d{3}", "abc"),
    (r"^[a-z_]+$", "add_to_cart"),
    (r"^[a-z_]+$", "Add_to_cart"),
    (r"(?i)^ABC$", "abc"),
    (r"^\w+$", "héllo"),
    (r"^\w+$", "日本語"),
    (r"(?a)^\w+$", "héllo"),
    (r"(?<=a)b", "ab"),
    (r"(?<!a)b", "ab"),
    (r"foo(?!bar)", "foobar"),
    (r"foo(?=bar)", "foobar"),
    (r"^(?P<n>a)(?P=n)$", "aa"),
    (r"^x$", "x\n"),
    (r"^x\Z", "x\n"),
    (r"(?s)a.b", "a\nb"),
    (r"a.b", "a\nb"),
    (r"(?m)^b$", "a\nb"),
    (r"^SKU-\d+$", "SKU-42"),
    (r"^u[0-9]+$", "u12x"),
    (r"\bfoo\b", "a foo."),
    (r"^.$", "\U0001f600"),
]


@pytest.mark.parametrize(("pattern", "value"), ORDINARY_CASES)
def test_ordinary_patterns_match_as_re_matches_them(pattern: str, value: str) -> None:
    expected = re.search(pattern, value)
    compiled = safe_regex.compile_pattern(pattern)
    found = safe_regex.search(compiled, value)
    assert (found.group(0) if found else None) == (expected.group(0) if expected else None)
    assert safe_regex.PatternGuard().search(compiled, value) is (expected is not None)


@pytest.mark.parametrize(
    "pattern",
    [
        "(unclosed",
        # Syntax ``regex`` reads and ``re`` refuses stays refused: the patterns a
        # save accepts are the ones it accepted before.
        r"\p{L}",
        r"[\d-z]",
    ],
)
def test_compile_refuses_what_re_refuses(pattern: str) -> None:
    with pytest.raises(safe_regex.PatternError):
        safe_regex.compile_pattern(pattern)


def test_compile_keeps_re_error_text() -> None:
    with pytest.raises(safe_regex.PatternError) as caught:
        safe_regex.compile_pattern("(unclosed")
    with pytest.raises(re.error) as original:
        re.compile("(unclosed")
    assert str(caught.value) == str(original.value)


def test_compile_refuses_flags_regex_numbers_differently() -> None:
    # ``re.ASCII`` is 256, which ``regex`` reads as VERSION1.
    with pytest.raises(ValueError, match="unsupported regex flags"):
        safe_regex.compile_pattern("a", re.ASCII)


def test_a_catastrophic_match_times_out() -> None:
    compiled = safe_regex.compile_pattern(CATASTROPHIC)

    def _search() -> None:
        with pytest.raises(TimeoutError):
            safe_regex.search(compiled, STALLING_VALUE)

    _, elapsed = _timed(_search)
    assert elapsed < BOUND_SECONDS


def test_the_guard_gives_a_pattern_up_after_its_first_timeout() -> None:
    compiled = safe_regex.compile_pattern(CATASTROPHIC)
    other = safe_regex.compile_pattern(r"^a+$")
    guard = safe_regex.PatternGuard()
    assert guard.search(compiled, "aaaa") is True
    assert not guard.gave_up(compiled)

    results, elapsed = _timed(lambda: [guard.search(compiled, STALLING_VALUE) for _ in range(200)])

    # 200 values cost about one timeout, not 200 of them.
    assert elapsed < BOUND_SECONDS
    assert results == [None] * 200
    assert guard.gave_up(compiled)
    # Given up means given up, even on a value it could decide.
    assert guard.search(compiled, "aaaa") is None
    # Another pattern in the same loop is unaffected.
    assert guard.search(other, "aaaa") is True


def test_the_guard_gives_a_pattern_up_once_its_budget_is_spent() -> None:
    compiled = safe_regex.compile_pattern(r"^a+$")
    guard = safe_regex.PatternGuard(budget_seconds=0.0)
    assert guard.search(compiled, "aaaa") is None
    assert guard.fullmatch(compiled, "aaaa") is None
    assert guard.gave_up(compiled)


def test_the_guard_gives_every_pattern_up_once_the_total_budget_is_spent() -> None:
    # A comment group makes each pattern distinct without changing what it
    # matches, so only the total budget can stop the loop early.
    patterns = [safe_regex.compile_pattern(f"(?#{i}){CATASTROPHIC}") for i in range(100)]
    guard = safe_regex.PatternGuard(total_budget_seconds=0.5)

    results, elapsed = _timed(lambda: [guard.search(p, STALLING_VALUE) for p in patterns])

    # 100 distinct patterns cost the total budget, not 100 timeouts.
    assert elapsed < BOUND_SECONDS
    assert results == [None] * 100
    assert guard.search(safe_regex.compile_pattern("a"), "a") is None


def test_the_guard_fullmatch_returns_the_match() -> None:
    compiled = safe_regex.compile_pattern(r"(\w+)_(\d+)")
    guard = safe_regex.PatternGuard()
    hit = guard.fullmatch(compiled, "sku_42")
    assert hit is not None
    assert hit.groups() == ("sku", "42")
    assert guard.fullmatch(compiled, "sku_42!") is None
    assert not guard.gave_up(compiled)


def test_a_guard_without_a_budget_gives_up_only_on_a_timeout() -> None:
    compiled = safe_regex.compile_pattern(r"^a+$")
    guard = safe_regex.PatternGuard(budget_seconds=math.inf)
    assert [guard.search(compiled, "aaaa") for _ in range(1000)] == [True] * 1000
    assert not guard.gave_up(compiled)


# ---------------------------------------------------------------------------
# Save-time validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model", [FieldDefinitionCreate, FieldDefinitionUpdate])
def test_field_contract_regex_screen_keeps_its_message(
    model: type[FieldDefinitionCreate] | type[FieldDefinitionUpdate],
) -> None:
    base: dict[str, object] = {"name": "sku", "display_name": "SKU", "field_type": "string"}
    payload = base if model is FieldDefinitionCreate else {}
    with pytest.raises(ValidationError, match=r"Invalid regex: missing \)"):
        model.model_validate({**payload, "contract_regex": "(unclosed"})
    with pytest.raises(ValidationError, match=r"Invalid regex: bad escape \\p"):
        model.model_validate({**payload, "contract_regex": r"\p{L}"})
    accepted = model.model_validate({**payload, "contract_regex": CATASTROPHIC})
    assert accepted.contract_regex == CATASTROPHIC


def test_scan_config_pattern_screens_keep_their_messages() -> None:
    with pytest.raises(ValidationError, match=r"invalid regex pattern: missing \)"):
        EventGroupCondition(field="screen", pattern="(unclosed")
    with pytest.raises(ValueError, match=r"invalid prerelease pattern: missing \)"):
        validate_prerelease_pattern("(unclosed")
    assert validate_prerelease_pattern(r"-rc\d+$") == r"-rc\d+$"


def test_property_schema_pattern_screen_keeps_its_message() -> None:
    with pytest.raises(PropertySchemaError, match="'pattern' is not a valid regex"):
        validate_property_schema({"type": "string", "pattern": r"[\d-z]"})
    assert validate_property_schema({"type": "string", "pattern": "^sku_[0-9]+$"})["pattern"] == (
        "^sku_[0-9]+$"
    )


# ---------------------------------------------------------------------------
# Plan validation
# ---------------------------------------------------------------------------


def test_plan_validation_reports_a_slow_contract_as_unevaluable() -> None:
    fd = PlanField("code", "string", regex=CATASTROPHIC)

    findings, elapsed = _timed(lambda: check_field_contract(fd, STALLING_VALUE))

    assert elapsed < BOUND_SECONDS
    assert [(f.code, f.severity, f.field) for f in findings] == [
        ("unevaluable_contract", "warning", "code")
    ]
    assert "took too long" in findings[0].message
    # An ordinary value against the same pattern is still judged.
    assert check_field_contract(fd, "aaaa") == []
    assert [f.code for f in check_field_contract(fd, "b")] == ["value_not_allowed"]


def test_plan_validation_gives_the_pattern_up_for_the_rest_of_the_request() -> None:
    type_id = uuid.uuid4()
    plan = PlanSnapshot(
        types_by_name={
            "se": PlanEventType(
                id=type_id,
                name="se",
                name_format=None,
                fields={"code": PlanField("code", "string", regex=CATASTROPHIC)},
            )
        },
        events=[],
    )

    def _check(value: str) -> list[tuple[str, str]]:
        res = resolve_item(ValidationItem(ref="r", event_type="se", fields={"code": value}), plan)
        return [(f.code, f.severity) for f in check_item(res, plan, None)]

    before = _check("aaaa")
    verdicts, elapsed = _timed(lambda: [_check(STALLING_VALUE) for _ in range(500)])
    after = _check("aaaa")

    assert elapsed < BOUND_SECONDS
    assert before == []
    assert verdicts == [[("unevaluable_contract", "warning")]] * 500
    # The snapshot is one request: the pattern stays given up for its other items.
    assert after == [("unevaluable_contract", "warning")]


def test_plan_validation_templates_are_bounded() -> None:
    # Lazy holes between a recurring literal backtrack polynomially.
    template = "promo_${a}_${b}_${c}_${d}_${e}_shown"
    subject = "promo_" + "x_" * 300

    (findings, checked), elapsed = _timed(
        lambda: check_template_value("label", template, subject, ctx=None, variable_allowed={})
    )

    assert elapsed < BOUND_SECONDS
    assert (findings, checked) == ([], set())
    found, ok = check_template_value(
        "label", "promo_${promo_id}_shown", "promo_7_shown", ctx=None, variable_allowed={}
    )
    assert (found, ok) == ([], {"promo_id"})


def _templated_plan() -> tuple[PlanSnapshot, PlanEvent]:
    type_id = uuid.uuid4()
    event = PlanEvent(
        id=uuid.uuid4(),
        event_type_id=type_id,
        name="promo",
        identity="promo_${a}_${b}_${c}_${d}_${e}_shown",
        status="live",
    )
    plan = PlanSnapshot(
        types_by_name={
            "legacy": PlanEventType(id=type_id, name="legacy", name_format=None, fields={})
        },
        events=[event],
    )
    return plan, event


def test_plan_validation_identity_lookup_is_bounded() -> None:
    plan, event = _templated_plan()
    hit = resolve_item(ValidationItem(ref="r", name="promo_1_2_3_4_5_shown"), plan)
    assert hit.event == event

    res, elapsed = _timed(
        lambda: resolve_item(ValidationItem(ref="r", name="promo_" + "x_" * 300), plan)
    )

    assert elapsed < BOUND_SECONDS
    assert res.event is None
    assert [f.code for f in res.findings] == ["unknown_event"]


def test_plan_validation_gives_a_template_up_for_the_rest_of_the_request() -> None:
    plan, event = _templated_plan()
    # Distinct names, so the per-query memo cannot help: each would cost the
    # whole match timeout if the template were run on every one of them.
    names = [f"promo_{i}" + "x_" * 240 for i in range(100)]

    results, elapsed = _timed(
        lambda: [resolve_item(ValidationItem(ref="r", name=name), plan) for name in names]
    )

    assert elapsed < BOUND_SECONDS
    assert all(res.event is None for res in results)
    # Given up for this snapshot, i.e. this request, even on a name it fits.
    late = resolve_item(ValidationItem(ref="r", name="promo_6_7_8_9_0_shown"), plan)
    assert late.event is None
    # The next request starts over.
    fresh, _ = _templated_plan()
    again = resolve_item(ValidationItem(ref="r", name="promo_6_7_8_9_0_shown"), fresh)
    assert again.event is not None
    assert again.event.identity == event.identity


def test_plan_validation_stored_templates_share_the_request_guard() -> None:
    guard = safe_regex.PatternGuard()
    template = "promo_${a}_${b}_${c}_${d}_${e}_shown"
    subjects = [f"promo_{i}" + "x_" * 240 for i in range(100)]

    results, elapsed = _timed(
        lambda: [
            check_template_value(
                "label", template, subject, ctx=None, variable_allowed={}, guard=guard
            )
            for subject in subjects
        ]
    )

    assert elapsed < BOUND_SECONDS
    assert results == [([], set())] * 100


@pytest.mark.asyncio
async def test_validate_route_returns_an_unevaluable_finding_instead_of_stalling(
    client: AsyncClient,
) -> None:
    slug = "pv-slow-regex"
    created = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    assert created.status_code == 201, created.text
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={
            "name": "se",
            "display_name": "Structured",
            "field_definitions": [
                {
                    "name": "code",
                    "display_name": "Code",
                    "field_type": "string",
                    "contract_regex": CATASTROPHIC,
                }
            ],
        },
    )
    assert event_type.status_code == 201, event_type.text

    items: list[dict[str, object]] = [
        {"event_type": "se", "fields": {"code": "aaaa"}},
        {"event_type": "se", "fields": {"code": "b"}},
        *({"event_type": "se", "fields": {"code": STALLING_VALUE}} for _ in range(20)),
    ]
    started = time.perf_counter()
    resp = await client.post(f"/api/v1/projects/{slug}/plan/validate", json={"items": items})
    elapsed = time.perf_counter() - started

    assert resp.status_code == 200, resp.text
    assert elapsed < BOUND_SECONDS
    body = resp.json()
    results = body["items"]
    assert results[0]["status"] == "ok"
    assert [f["code"] for f in results[1]["findings"]] == ["value_not_allowed"]
    for result in results[2:]:
        assert result["status"] == "warning"
        assert [(f["code"], f["severity"], f["field"]) for f in result["findings"]] == [
            ("unevaluable_contract", "warning", "code")
        ]
    assert body["summary"] == {"ok": 1, "warnings": 20, "errors": 1}


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


class _RowsAdapter(SyntheticAdapter):
    """The Python fallback over fixed rows, with the default (Python) regex probe."""

    def __init__(self, rows: list[tuple[object, ...]]) -> None:  # no dataset needed
        self._rows = rows

    def get_preview_rows(  # type: ignore[override]
        self, base_query: str, limit: int = 10, **_kwargs: object
    ) -> tuple[list[str], list[tuple[object, ...]]]:
        return ["code", "country"], self._rows


def _regex_expectation(field: str, pattern: str) -> FieldContractExpectation:
    return FieldContractExpectation(
        field_name=field, drift_type="regex_violation", threshold=0.0, regex=pattern
    )


def test_fallback_contract_check_skips_a_slow_pattern_and_keeps_the_rest() -> None:
    rows: list[tuple[object, ...]] = [(STALLING_VALUE, "us")] * 1000 + [("aaaa", "US")]
    adapter = _RowsAdapter(rows)
    slow = _regex_expectation("code", CATASTROPHIC)
    country = _regex_expectation("country", "^[A-Z]{2}$")

    violations, elapsed = _timed(
        lambda: adapter.validate_field_contracts("SELECT * FROM events", [slow, country])
    )

    assert elapsed < BOUND_SECONDS
    # The slow pattern is dropped and recorded; the other contract still ran.
    assert [(v.field_name, v.bad_count, v.total_count) for v in violations] == [
        ("country", 1000, 1001)
    ]
    assert adapter.take_skipped_field_contracts() == [slow]


def test_fallback_contract_check_judges_ordinary_patterns_as_before() -> None:
    adapter = _RowsAdapter([("aaaa", "US"), ("b", "us")])
    violations = adapter.validate_field_contracts(
        "SELECT * FROM events", [_regex_expectation("code", CATASTROPHIC)]
    )
    assert [(v.field_name, v.bad_count, v.total_count, v.sample_value) for v in violations] == [
        ("code", 1, 2, "b")
    ]
    assert adapter.take_skipped_field_contracts() == []


def test_prerelease_pattern_that_times_out_reads_as_no_match() -> None:
    pattern = compile_prerelease_pattern(CATASTROPHIC)
    assert pattern is not None

    versions = [STALLING_VALUE, "1.2.0", "1.3.0-beta.1"]

    released, elapsed = _timed(lambda: released_versions(versions, prerelease_pattern=pattern))

    assert elapsed < BOUND_SECONDS
    # No match falls back to the SemVer default: only the tagged build is out.
    assert released == {STALLING_VALUE, "1.2.0"}
    assert is_prerelease_version("aa", prerelease_pattern=pattern) is True
    assert is_prerelease_version("1.0+internal", prerelease_pattern=re.compile("internal"))
    assert not is_prerelease_version("1.0", prerelease_pattern=re.compile("internal"))


def test_released_versions_gives_a_slow_prerelease_pattern_up_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pattern = compile_prerelease_pattern(CATASTROPHIC)
    assert pattern is not None
    # Distinct stalling versions: each would cost the whole match timeout.
    versions = [f"{STALLING_VALUE}{i}" for i in range(100)]

    with caplog.at_level(logging.WARNING, logger="tripl.services.version_activation"):
        released, elapsed = _timed(lambda: released_versions(versions, prerelease_pattern=pattern))

    assert elapsed < BOUND_SECONDS
    assert released == set(versions)
    slow = [r for r in caplog.records if "took too long" in r.getMessage()]
    assert len(slow) == 1


def test_prerelease_pattern_with_an_inline_ascii_flag_still_matches() -> None:
    # ``re`` reports an inline ``(?a)`` as ``re.ASCII`` in the compiled flags.
    # The versions carry no SemVer prerelease tag, so the pattern decides.
    pattern = compile_prerelease_pattern(r"(?a)rc\w+$")
    assert pattern is not None
    assert pattern.flags & re.ASCII

    assert is_prerelease_version("7.1rcx", prerelease_pattern=pattern) is True
    assert is_prerelease_version("7.1rc\u00e9", prerelease_pattern=pattern) is False
    assert is_prerelease_version("7.1", prerelease_pattern=pattern) is False
    assert released_versions(["7.1rcx", "7.1"], prerelease_pattern=pattern) == {"7.1"}


def test_event_group_condition_that_times_out_does_not_group() -> None:
    rules: list[dict[str, object]] = [
        {"name": "Grouped", "conditions": [{"field": "code", "pattern": CATASTROPHIC}]}
    ]

    match, elapsed = _timed(lambda: apply_event_group_rules("raw", {"code": STALLING_VALUE}, rules))

    assert elapsed < BOUND_SECONDS
    assert match.event_name == "raw"
    assert match.matched_rule_name is None
    grouped = apply_event_group_rules("raw", {"code": "aaaa"}, rules)
    assert grouped.matched_rule_name == "Grouped"
    assert grouped.event_name == "Grouped"


def test_event_group_rules_give_a_slow_condition_up_for_the_rest_of_the_rows() -> None:
    rules: list[dict[str, object]] = [
        {"name": "Grouped", "conditions": [{"field": "code", "pattern": CATASTROPHIC}]}
    ]
    guard = group_rule_guard()
    assert apply_event_group_rules("raw", {"code": "aaaa"}, rules, guard=guard).matched_rule_name
    rows = [{"code": f"{STALLING_VALUE}{i}"} for i in range(100)]

    matches, elapsed = _timed(
        lambda: [apply_event_group_rules("raw", row, rules, guard=guard) for row in rows]
    )

    assert elapsed < BOUND_SECONDS
    assert all(m.matched_rule_name is None for m in matches)
    # Given up for this pass, even on a row it would group.
    late = apply_event_group_rules("raw", {"code": "aaaa"}, rules, guard=guard)
    assert late.matched_rule_name is None


def test_plan_events_gives_a_slow_group_condition_up_for_the_rest_of_the_rows() -> None:
    rules: list[dict[str, object]] = [
        {"name": "Grouped", "conditions": [{"field": "code", "pattern": CATASTROPHIC}]}
    ]
    stalling: list[tuple[object, ...]] = [(f"{STALLING_VALUE}{i}", 1) for i in range(100)]
    analysis = BreakdownAnalysis(
        results={
            "code": CardinalityResult(
                column=ColumnInfo("code", "String"),
                count=2,
                is_low=True,
                sample_values=["aaaa"],
            ),
        },
        rows=[("aaaa", 1), *stalling],
        reg_names=["code"],
        json_names=[],
    )

    plan, elapsed = _timed(
        lambda: plan_events(analysis, {"code": uuid.uuid4()}, event_group_rules=rules)
    )

    assert elapsed < BOUND_SECONDS
    # The first row is grouped; the rest are not, and cost one timeout together.
    assert plan.events_grouped == 1


def test_name_rule_split_is_bounded() -> None:
    rule = compile_rule("{a}_{b}_{c}_{d}_{e}_{f}_{g}_tap")
    assert rule is not None

    split, elapsed = _timed(lambda: rule.split("x_" * 120))

    assert elapsed < BOUND_SECONDS
    assert split is None
    ordinary = compile_rule("{screen}_{element}_{action}")
    assert ordinary is not None
    assert ordinary.split("shop_promo_card_tap") == ("shop", "promo", "card_tap")
    fixed = compile_rule("app:{screen}_view")
    assert fixed is not None
    assert fixed.split("APP:home_VIEW") == ("home",)


def test_search_name_format_read_back_is_bounded() -> None:
    slow_format = "{a}_{b}_{c}_{d}_{e}_{f}_tap"
    slow = _name_format_regex(slow_format)
    assert slow is not None

    parsed, elapsed = _timed(lambda: _parse_event_name("x_" * 150, [(slow_format, slow)]))

    assert elapsed < BOUND_SECONDS
    assert parsed == []
    ordinary = _name_format_regex("{a}_{b}_tap")
    assert ordinary is not None
    read = _parse_event_name("shop_open_tap", [("{a}_{b}_tap", ordinary)])
    assert [(p.name_format, p.values) for p in read] == [("{a}_{b}_tap", ("shop", "open"))]
