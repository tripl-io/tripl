"""The Markdown changelog between two plan revisions: builder, renderers and route."""

from __future__ import annotations

import random
import uuid
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from tripl.main import app
from tripl.schemas.plan_revision import PlanDiffEntry, PlanFieldChange, PlanValueChange
from tripl.services.plan.plan_changelog import (
    SLACK_MAX_CHARS,
    build_changelog,
    escape_markdown,
    render_markdown,
    render_slack,
)

HOSTILE = "<!channel>*x*\n# h"


def _entry(
    entity_type: str,
    kind: str,
    name: str,
    *,
    parent: str | None = None,
    entity_id: str | None = None,
    field_changes: list[PlanFieldChange] | None = None,
    housekeeping: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> PlanDiffEntry:
    return PlanDiffEntry.model_validate(
        {
            "entity_type": entity_type,
            "kind": kind,
            "name": name,
            "parent": parent,
            "entity_id": entity_id,
            "field_changes": field_changes or [],
            "housekeeping": housekeeping,
            "before": before,
            "after": after,
        }
    )


def _change(field: str, before: Any, after: Any, **kwargs: Any) -> PlanFieldChange:
    return PlanFieldChange(field=field, before=before, after=after, **kwargs)


def _sample() -> list[PlanDiffEntry]:
    return [
        _entry("event", "added", "signup", parent="auth"),
        _entry("event", "removed", "old_login", parent="auth", entity_id="e1"),
        _entry("event", "added", "login", parent="auth", entity_id="e1"),
        _entry(
            "event",
            "changed",
            "legacy_buy",
            parent="shop",
            field_changes=[
                _change("status", "implemented", "deprecated"),
                _change("sunset_at", None, "2027-01-01"),
                _change("superseded_by", None, "buy"),
            ],
        ),
        _entry(
            "field_definition",
            "changed",
            "amount",
            parent="shop",
            field_changes=[
                _change("field_type", "string", "number"),
                _change("description", "a secret description", "another"),
            ],
        ),
        _entry(
            "event",
            "changed",
            "tagged",
            parent="shop",
            field_changes=[
                _change(
                    "tags",
                    ["a"],
                    ["a", "b"],
                    items=[PlanValueChange(key="b", kind="added")],
                )
            ],
        ),
        _entry("variable", "removed", "unused", housekeeping="retired"),
        _entry("event_type", "added", "billing"),
    ]


def test_items_are_classified_and_ordered() -> None:
    items, summary, housekeeping = build_changelog(_sample())

    assert housekeeping == 1
    assert summary == {"renamed": 1, "deprecated": 1, "removed": 0, "added": 2, "changed": 2}
    assert [(i.kind, i.entity_type, i.name) for i in items] == [
        ("renamed", "event", "login"),
        ("deprecated", "event", "legacy_buy"),
        ("added", "event_type", "billing"),
        ("added", "event", "signup"),
        ("changed", "event", "tagged"),
        ("changed", "field_definition", "amount"),
    ]
    renamed = items[0]
    assert renamed.previous_name == "old_login"
    deprecated = items[1]
    assert deprecated.details == ["sunset_at: (none) → 2027-01-01", "superseded_by: (none) → buy"]
    by_name = {i.name: i for i in items}
    # Type-like fields show before and after; free text is named, never quoted.
    assert by_name["amount"].details == ["field_type: string → number", "description changed"]
    assert "secret" not in "".join(by_name["amount"].details)
    assert by_name["tagged"].details == ["tags: +b"]


def test_order_does_not_depend_on_input_order() -> None:
    entries = _sample()
    expected = build_changelog(entries)
    for seed in range(5):
        shuffled = entries[:]
        random.Random(seed).shuffle(shuffled)
        assert build_changelog(shuffled) == expected


def test_a_removed_and_an_added_row_with_other_ids_are_not_a_rename() -> None:
    items, summary, _ = build_changelog(
        [
            _entry("event", "removed", "a", parent="p", entity_id="1"),
            _entry("event", "added", "b", parent="p", entity_id="2"),
            _entry("event", "removed", "c", parent="p"),
            _entry("event", "added", "d", parent="p"),
        ]
    )
    assert summary["renamed"] == 0
    assert summary["removed"] == 2
    assert summary["added"] == 2
    assert [i.name for i in items] == ["a", "c", "b", "d"]


def test_collection_members_are_capped() -> None:
    members = [PlanValueChange(key=f"k{i:02}", kind="added") for i in range(14)]
    items, _, _ = build_changelog(
        [_entry("event", "changed", "e", field_changes=[_change("tags", [], [], items=members)])]
    )
    detail = items[0].details[0]
    assert detail.endswith("+4 more")
    assert detail.count("+k") == 10


def test_long_values_are_cut() -> None:
    items, _, _ = build_changelog(
        [_entry("event", "changed", "e", field_changes=[_change("status", "x" * 500, "y")])]
    )
    assert len(items[0].details[0]) < 200


def test_markdown_escapes_hostile_names() -> None:
    items, summary, _ = build_changelog(
        [
            _entry("event", "added", HOSTILE, parent=HOSTILE),
            _entry("event", "removed", "gone", parent="p", entity_id="z"),
        ]
    )
    md = render_markdown(items, summary)

    assert "<!channel>" not in md
    assert "\n# h" not in md
    assert "*x*" not in md.replace("\\*x\\*", "")
    assert "\\<\\!channel\\>\\*x\\*" in md
    assert md.startswith("# Plan changes\n")
    assert "## Added" in md and "### Events" in md and "## Removed" in md


def test_markdown_of_nothing_is_no_changes() -> None:
    assert render_markdown([], {}) == "No changes.\n"
    assert escape_markdown("a\nb\x00c") == "a b c"


def test_markdown_mentions_housekeeping_count_only() -> None:
    md = render_markdown([], {}, housekeeping_count=3)
    assert "3 automatic housekeeping changes" in md


def test_slack_escapes_and_wraps_names_in_code_spans() -> None:
    items, summary, _ = build_changelog([_entry("event", "added", HOSTILE, parent="p`q")])
    text = render_slack(items, summary, heading="Plan changes: <b> merged", link="<u|l>")

    assert "<!channel>" not in text
    assert "&lt;!channel&gt;*x* # h" in text
    assert "`&lt;!channel&gt;*x* # h`" in text
    assert "`p'q`" in text
    assert "&lt;b&gt;" in text
    assert "\n# h" not in text
    assert text.endswith("<u|l>")


def test_slack_truncates_whole_lines_and_says_how_many_are_left() -> None:
    entries = [
        _entry("event", "added", f"event_{i:03}", parent="a_long_parent_name" * 3)
        for i in range(100)
    ] + [
        _entry("event", "removed", f"gone_{i:03}", parent="p", entity_id=str(i)) for i in range(40)
    ]
    items, summary, _ = build_changelog(entries)
    link = "<https://example.com/o/org/p/proj/branches/1|Open>"
    text = render_slack(items, summary, heading="Plan changes", link=link)

    assert len(text) <= SLACK_MAX_CHARS
    assert text.endswith(link)
    lines = text.splitlines()
    assert sum(1 for line in lines if line.startswith("• ")) <= 30
    # 15 per section, whole lines only.
    removed_at = lines.index("*Removed*")
    added_at = lines.index("*Added*")
    assert added_at - removed_at - 2 == 15
    assert any(line.startswith("…and 110 more changes") for line in lines)
    assert all(line.endswith("`") or "…" in line or not line.startswith("• ") for line in lines)


def test_slack_small_changelog_has_no_overflow_line() -> None:
    items, summary, _ = build_changelog([_entry("event", "added", "e", parent="p")])
    assert "more changes" not in render_slack(items, summary, heading="h")


# --- route ----------------------------------------------------------------


async def _project_with_two_revisions(client: AsyncClient, slug: str) -> tuple[str, str]:
    assert (
        await client.post("/api/v1/projects", json={"name": "C", "slug": slug})
    ).status_code == 201
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "pv", "display_name": "Page View"}
    )
    before = await client.post(f"/api/v1/projects/{slug}/revisions", json={"summary": "a"})
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et.json()["id"], "name": HOSTILE},
    )
    assert event.status_code == 201, event.text
    after = await client.post(f"/api/v1/projects/{slug}/revisions", json={"summary": "b"})
    return before.json()["id"], after.json()["id"]


@pytest.mark.asyncio
async def test_changelog_route_returns_markdown_and_items(client: AsyncClient) -> None:
    before, after = await _project_with_two_revisions(client, "cl-route")

    resp = await client.get(
        f"/api/v1/projects/cl-route/revisions/{after}/changelog?compare_to={before}"
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revision_id"] == after and body["compare_to"] == before
    assert body["summary"]["added"] == 1
    assert [(i["kind"], i["name"]) for i in body["items"]] == [
        ("added", HOSTILE.replace("\n", " "))
    ]
    assert "\n# h" not in body["markdown"]
    assert body["markdown"].startswith("# Plan changes\n")

    same = await client.get(
        f"/api/v1/projects/cl-route/revisions/{after}/changelog?compare_to={after}"
    )
    assert same.json()["markdown"] == "No changes.\n"


@pytest.mark.asyncio
async def test_changelog_route_unknown_revision_is_404(client: AsyncClient) -> None:
    before, _ = await _project_with_two_revisions(client, "cl-404")
    resp = await client.get(
        f"/api/v1/projects/cl-404/revisions/{uuid.uuid4()}/changelog?compare_to={before}"
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_a_read_only_key_can_read_the_changelog(client: AsyncClient) -> None:
    before, after = await _project_with_two_revisions(client, "cl-read")
    key = await client.post("/api/v1/me/api-keys", json={"name": "agent", "scope": "read"})
    assert key.status_code == 201, key.text
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        resp = await other.get(
            f"/api/v1/projects/cl-read/revisions/{after}/changelog?compare_to={before}",
            headers={"Authorization": f"Bearer {key.json()['token']}"},
        )
    assert resp.status_code == 200, resp.text


def test_event_type_rename_does_not_report_its_children_as_removed_and_added() -> None:
    entries = [
        _entry("event_type", "removed", "checkout", entity_id="t1"),
        _entry("event_type", "added", "purchase", entity_id="t1"),
        _entry("event", "removed", "pay", parent="checkout", entity_id="e1"),
        _entry("event", "added", "pay", parent="purchase", entity_id="e1"),
        _entry("field_definition", "removed", "amount", parent="checkout", entity_id="f1"),
        _entry("field_definition", "added", "amount", parent="purchase", entity_id="f1"),
    ]
    items, summary, _ = build_changelog(entries)
    assert summary == {"renamed": 1, "deprecated": 0, "removed": 0, "added": 0, "changed": 0}
    assert [(i.kind, i.name, i.previous_name) for i in items] == [
        ("renamed", "purchase", "checkout")
    ]


def test_event_moved_to_another_type_is_one_changed_item() -> None:
    items, summary, _ = build_changelog(
        [
            _entry("event", "removed", "pay", parent="cart", entity_id="e1"),
            _entry("event", "added", "pay", parent="orders", entity_id="e1"),
        ]
    )
    assert summary["removed"] == summary["added"] == 0
    assert [(i.kind, i.parent, i.details) for i in items] == [
        ("changed", "orders", ["moved from cart"])
    ]


def test_rename_and_deprecate_in_one_merge_keeps_both() -> None:
    items, summary, _ = build_changelog(
        [
            _entry(
                "event",
                "removed",
                "old_pay",
                parent="cart",
                entity_id="e1",
                before={"status": "active", "title": "x"},
            ),
            _entry(
                "event",
                "added",
                "pay",
                parent="cart",
                entity_id="e1",
                after={"status": "deprecated", "title": "x"},
            ),
        ]
    )
    assert summary["deprecated"] == 1
    assert summary["renamed"] == 0
    assert (items[0].name, items[0].previous_name) == ("pay", "old_pay")


def test_rename_carries_other_field_changes() -> None:
    items, _, _ = build_changelog(
        [
            _entry(
                "field_definition",
                "removed",
                "a",
                parent="p",
                entity_id="f1",
                before={"field_type": "string"},
            ),
            _entry(
                "field_definition",
                "added",
                "b",
                parent="p",
                entity_id="f1",
                after={"field_type": "number"},
            ),
        ]
    )
    assert items[0].kind == "renamed"
    assert items[0].details == ["field_type: string → number"]
