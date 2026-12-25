"""The filters of the alert inbox.

Each filter applies to the BUILT groups, beside ``status``, so the page's own
``total`` counts what was asked for. An unknown value is a 422, never an empty
page that reads as "no incidents".
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from tripl.models.alert_delivery import AlertDeliveryStatus
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.domain_enums import AnomalyDirection, MetricScopeType
from tripl.services._alerting_deliveries import InboxFilters
from tripl.tests._alert_world import (
    _build_rule,
    _inbox_item,
    _seed_destination_rule_delivery,
    _seed_inbox_delivery,
    _seed_inbox_fixture,
)
from tripl.tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_alert_inbox_rejects_unknown_status_instead_of_reporting_empty(
    client: AsyncClient,
) -> None:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Inbox Enums", "slug": "inbox-enums", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    delivery_id, _destination_id, _rule_id = await _seed_destination_rule_delivery(
        project_id, status=AlertDeliveryStatus.sent.value
    )
    # A correlated item is what promotes a delivery into an inbox group; with no
    # AlertCorrelationState the group's effective status is `open`.
    group_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            AlertDeliveryItem(
                delivery_id=uuid.UUID(delivery_id),
                scope_type="project_total",
                scope_ref=str(uuid.uuid4()),
                scope_name="Project total",
                bucket=datetime.now(UTC) - timedelta(hours=1),
                direction="spike",
                actual_count=20,
                expected_count=10,
                absolute_delta=10,
                percent_delta=100.0,
                correlation_group_id=group_id,
            )
        )
        await session.commit()

    base = "/api/v1/projects/inbox-enums/alert-inbox"
    rejected = await client.get(base, params={"status": "BOGUS"})
    assert rejected.status_code == 422, rejected.text

    accepted = await client.get(base, params={"status": "open"})
    assert accepted.status_code == 200
    assert accepted.json()["total"] == 1

    # Filtering still narrows: a real-but-non-matching member returns no groups.
    other = await client.get(base, params={"status": "resolved"})
    assert other.status_code == 200
    assert other.json()["total"] == 0


async def _seed_filterable_inbox(client: AsyncClient) -> dict[str, uuid.UUID]:
    """Three incidents that differ in every axis the filters read."""
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Inbox Filters", "slug": "inbox-filters", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    groups = {"fresh_spike": uuid.uuid4(), "old_drop": uuid.uuid4(), "release": uuid.uuid4()}
    plan = [
        (groups["fresh_spike"], now - timedelta(hours=1), "event", 120.0, "Checkout completed"),
        (groups["old_drop"], now - timedelta(days=5), "event", -60.0, "Signup started"),
        (
            groups["release"],
            now - timedelta(hours=2),
            "release_regression",
            -40.0,
            "Acme 7.4 rollout",
        ),
    ]
    for group_id, created_at, scope_type, delta, scope_name in plan:
        await _seed_inbox_delivery(
            project_id,
            scan_config_id=scan_config_id,
            destination_id=destination_id,
            rule_id=rule_ids[0],
            created_at=created_at,
            items=[
                _inbox_item(
                    scope_type=scope_type,
                    bucket=created_at,
                    percent_delta=delta,
                    correlation_group_id=group_id,
                    scope_name=scope_name,
                )
            ],
        )
    return groups


class _ExplodingRows(list):
    """A row list that refuses to be read.

    The only way to assert that the scope text was NOT built: the work is
    invisible from the outside, and a timing assertion on an SBC proves nothing.
    """

    def __iter__(self):  # type: ignore[override]
        raise AssertionError("the scope haystack was built for a filter that does not search")


def test_inbox_filters_build_the_scope_text_only_when_something_searches() -> None:
    """A keyword argument is evaluated before the call.

    Passing ``scope_haystack=_scope_haystack(rows)`` therefore built that text
    for every group of every request — a set, a sort, a join and a casefold over
    every delivery item — including the overwhelmingly common request that
    searches for nothing (Copilot, PR #162). ``matches`` takes the rows instead
    and reads them last, after every cheap predicate has had its say.
    """
    group = SimpleNamespace(
        latest_delivery_at=datetime.now(UTC),
        scope_types=["event"],
        direction="drop",
    )

    # Filtering by a date, a kind and a direction touches no row.
    for filters in (
        InboxFilters(last_fired_from=datetime.now(UTC) - timedelta(days=1)),
        InboxFilters(scope_type=MetricScopeType.event),
        InboxFilters(direction=AnomalyDirection.drop),
        # A cleared search box posts whitespace, which is not a search.
        InboxFilters(scope="   "),
    ):
        assert filters.matches(group, rows=_ExplodingRows()) is True

    # …and a filter that no longer needs to look does not look either: the
    # direction says no before the scope text would have been built.
    assert (
        InboxFilters(direction=AnomalyDirection.spike, scope="anything").matches(
            group, rows=_ExplodingRows()
        )
        is False
    )

    # `is_active` is what keeps the loop itself off an unfiltered request.
    assert InboxFilters().is_active is False
    assert InboxFilters(scope="  ").is_active is False
    assert InboxFilters(direction=AnomalyDirection.drop).is_active is True


@pytest.mark.asyncio
async def test_inbox_filters_by_when_the_incident_last_fired(client: AsyncClient) -> None:
    """The filter the reporter asked for first, on the column the card leads
    with: `latest_delivery_at`, not when the incident started."""
    groups = await _seed_filterable_inbox(client)
    base = "/api/v1/projects/inbox-filters/alert-inbox"
    now = datetime.now(UTC)

    everything = await client.get(base)
    assert everything.status_code == 200
    assert everything.json()["total"] == 3

    recent = await client.get(
        base, params={"last_fired_from": (now - timedelta(days=1)).isoformat()}
    )
    assert recent.status_code == 200
    assert {item["correlation_group_id"] for item in recent.json()["items"]} == {
        str(groups["fresh_spike"]),
        str(groups["release"]),
    }
    # `total` counts what was asked for, the way it does for `status` — a filter
    # that narrows the page but not the count is how "3 incidents" ends up above
    # two cards.
    assert recent.json()["total"] == 2

    stale = await client.get(base, params={"last_fired_to": (now - timedelta(days=1)).isoformat()})
    assert stale.status_code == 200
    assert [item["correlation_group_id"] for item in stale.json()["items"]] == [
        str(groups["old_drop"])
    ]

    window = await client.get(
        base,
        params={
            "last_fired_from": (now - timedelta(hours=3)).isoformat(),
            "last_fired_to": (now - timedelta(minutes=90)).isoformat(),
        },
    )
    assert window.status_code == 200
    assert [item["correlation_group_id"] for item in window.json()["items"]] == [
        str(groups["release"])
    ]

    # A bare date carries no zone. The stored column is naive under SQLite and
    # aware under Postgres, so an un-normalized comparison is a TypeError on one
    # engine and correct on the other — the worst shape a comparison can have.
    naive = await client.get(
        base, params={"last_fired_from": (now - timedelta(days=1)).replace(tzinfo=None).isoformat()}
    )
    assert naive.status_code == 200
    assert naive.json()["total"] == 2


@pytest.mark.asyncio
async def test_inbox_filters_by_scope_type_and_direction(client: AsyncClient) -> None:
    groups = await _seed_filterable_inbox(client)
    base = "/api/v1/projects/inbox-filters/alert-inbox"

    releases = await client.get(base, params={"scope_type": "release_regression"})
    assert releases.status_code == 200
    assert [item["correlation_group_id"] for item in releases.json()["items"]] == [
        str(groups["release"])
    ]

    drops = await client.get(base, params={"direction": "drop"})
    assert drops.status_code == 200
    assert {item["correlation_group_id"] for item in drops.json()["items"]} == {
        str(groups["old_drop"]),
        str(groups["release"]),
    }

    combined = await client.get(base, params={"scope_type": "event", "direction": "drop"})
    assert combined.status_code == 200
    assert [item["correlation_group_id"] for item in combined.json()["items"]] == [
        str(groups["old_drop"])
    ]

    # Enums, for the reason `status` is one: a typo has to be a 422
    # rather than an empty inbox nobody can explain.
    for params in ({"scope_type": "BOGUS"}, {"direction": "BOGUS"}):
        rejected = await client.get(base, params=params)
        assert rejected.status_code == 422, f"{params} was accepted: {rejected.text}"


@pytest.mark.asyncio
async def test_inbox_scope_search_reaches_past_the_eight_name_display_cap(
    client: AsyncClient,
) -> None:
    """The search must read the incident's ROWS, not its response.

    `_build_inbox_group_response` truncates `scope_names` to eight entries, so a
    search over the payload silently cannot find the ninth scope of a wide
    incident — and a wide incident is exactly the one an operator needs to search
    rather than read.
    """
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Inbox Search", "slug": "inbox-search", "description": ""},
    )
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])
    scan_config_id, rule_ids, destination_id = await _seed_inbox_fixture(project_id)
    now = datetime.now(UTC)
    wide_group = uuid.uuid4()
    # Sorted, "zz_quiet_event" lands ninth and is dropped by the [:8] slice.
    names = [f"a{index}_noisy_event" for index in range(8)] + ["zz_quiet_event"]
    await _seed_inbox_delivery(
        project_id,
        scan_config_id=scan_config_id,
        destination_id=destination_id,
        rule_id=rule_ids[0],
        created_at=now - timedelta(hours=1),
        items=[
            _inbox_item(
                scope_type="event",
                bucket=now - timedelta(hours=1),
                percent_delta=120.0,
                correlation_group_id=wide_group,
                scope_name=name,
            )
            for name in names
        ],
    )

    base = "/api/v1/projects/inbox-search/alert-inbox"
    listed = await client.get(base)
    assert listed.status_code == 200
    assert listed.json()["items"][0]["scope_names"] == sorted(names)[:8]
    assert "zz_quiet_event" not in listed.json()["items"][0]["scope_names"]

    found = await client.get(base, params={"scope": "QUIET"})
    assert found.status_code == 200
    assert [item["correlation_group_id"] for item in found.json()["items"]] == [str(wide_group)]

    missing = await client.get(base, params={"scope": "nothing_is_called_this"})
    assert missing.status_code == 200
    assert missing.json()["total"] == 0

    # Whitespace is not a filter. A cleared search box posts one, and treating it
    # as a needle would empty the inbox.
    blank = await client.get(base, params={"scope": "   "})
    assert blank.status_code == 200
    assert blank.json()["total"] == 1

    # Nor is a NUL. `scope` is a FreeTextFilter like every other free-text filter
    # in the API, so U+0000 is stripped rather than searched for — the two
    # candidate answers are "match nothing" and "the filter the user plainly
    # meant", and schemas/text_filters.py argues for the second. Answering
    # differently here from the eight filters beside it would be inconsistent
    # rather than stricter. The repo-wide pin in test_text_filters.py is what
    # forces the decision to be made at all; this is what the decision WAS.
    laced = await client.get(base, params={"scope": "\x00"})
    assert laced.status_code == 200
    assert laced.json()["total"] == 1

    partial = await client.get(base, params={"scope": "qui\x00et"})
    assert partial.status_code == 200
    assert [item["correlation_group_id"] for item in partial.json()["items"]] == [str(wide_group)]


@pytest.mark.parametrize(
    ("scope_type", "flag", "direction"),
    [
        (MetricScopeType.schema.value, "include_schema_drifts", "spike"),
        (MetricScopeType.distribution.value, "include_distribution_drifts", "spike"),
        (MetricScopeType.variable_value_drift.value, "include_variable_value_drifts", "spike"),
        (MetricScopeType.release_regression.value, "include_release_regressions", "drop"),
    ],
)
def test_a_drift_family_ignores_the_direction_switches(
    scope_type: str, flag: str, direction: str
) -> None:
    """Drift kinds carry a placeholder direction; the switch matching it must not
    silently decide whether a rule that ticked the family hears of it."""
    from dataclasses import replace

    from tripl.alerting_matching import DriftAlertCandidate, rule_matches_anomaly

    candidate = DriftAlertCandidate(
        id=uuid.uuid4(),
        scan_config_id=uuid.uuid4(),
        scope_type=scope_type,
        scope_ref=str(uuid.uuid4()),
        event_id=uuid.uuid4(),
        event_type_id=None,
        bucket=datetime(2026, 12, 1, 12, tzinfo=UTC),
        direction=direction,
        actual_count=0,
        expected_count=200.0,
        drift_field="f",
        drift_type="t",
        sample_value="v",
    )
    off: dict[str, object] = (
        {"notify_on_spike": False} if direction == "spike" else {"notify_on_drop": False}
    )
    assert rule_matches_anomaly(_build_rule(**{flag: True}, **off), candidate) is True
    # Volume scopes keep the gate.
    event = replace(
        candidate, scope_type=MetricScopeType.event.value, actual_count=500.0, expected_count=100.0
    )
    assert rule_matches_anomaly(_build_rule(include_events=True, **off), event) is False
