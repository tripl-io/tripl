"""Columns the catalog sync keeps out of event fields, and the event types it may use."""

import uuid

from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.tests._metrics_world import _create_scan_config
from tripl.tests._metrics_world import source_never_late as source_never_late


def test_reserved_catalog_columns_includes_version_and_platform() -> None:
    from tripl.worker.tasks.metrics.tasks import reserved_catalog_columns

    full = ScanConfig(
        event_type_column="event_name",
        time_column="time",
        app_version_column="app_version",
        platform_column="platform",
    )
    assert reserved_catalog_columns(full) == {"event_name", "time", "app_version", "platform"}

    # Only the columns that are actually set are reserved.
    partial = ScanConfig(time_column="time", app_version_column="app_version")
    assert reserved_catalog_columns(partial) == {"time", "app_version"}

    assert reserved_catalog_columns(ScanConfig()) == set()


def test_reserved_catalog_columns_includes_event_group_rule_columns() -> None:
    """The column group rules match on is identity, so it must stay out of the catalog.

    It is the scan's SECOND grouping column and was the one the catalog sync did
    not know about: it auto-created a FieldDefinition for it and the scan filled
    that field with the rule's own regex. The demo shows it
    plainly — event_type_column is "event_type" while the rules key on
    "event_name", so reserving only the former left the latter exposed.
    """
    from tripl.worker.tasks.metrics.tasks import reserved_catalog_columns

    config = ScanConfig(
        event_type_column="event_type",
        time_column="event_time",
        event_group_rules=[
            {
                "name": "Home Screen View",
                "condition_logic": "all",
                "conditions": [{"field": "event_name", "pattern": r"^Home\ Screen\ View$"}],
            },
            {
                "name": "Checkout",
                "condition_logic": "any",
                "conditions": [
                    {"field": "event_name", "pattern": "^Purchase"},
                    {"field": "screen_name", "pattern": "^Checkout"},
                ],
            },
        ],
    )
    assert reserved_catalog_columns(config) == {
        "event_type",
        "event_time",
        "event_name",
        "screen_name",
    }


def test_reserved_catalog_columns_never_reserves_the_event_name_source() -> None:
    """A column the event name is built from outranks every reservation rule.

    Reserving it makes catalog_sync skip its FieldDefinition, and generate_events
    assembles format arguments only from columns that have one — so the name
    format is evaluated with its placeholder missing and collection dies with
    "the event name format references unknown keys".

    This is production's 'Old events (iOS)' config: group rules keyed on
    ``action`` plus ``event_name_format='{action}'``. Reserving
    ``action`` once took the scan down for 200 consecutive runs.
    """
    from tripl.worker.tasks.metrics.tasks import reserved_catalog_columns

    config = ScanConfig(
        time_column="time",
        event_name_format="{action}",
        event_group_rules=[
            {
                "name": "wind_alert_regularity_select_*",
                "condition_logic": "all",
                "conditions": [{"field": "action", "pattern": "^wind_alert_regularity_select_.*"}],
            }
        ],
    )
    assert reserved_catalog_columns(config) == {"time"}

    # A multi-key format is covered the same way, and a group-rule column the
    # name does NOT use stays reserved — the group-rule column reservation is intact.
    multi = ScanConfig(
        event_type_column="event_type",
        time_column="time",
        app_version_column="app_version",
        event_name_format="{category}:{action}",
        event_group_rules=[
            {
                "conditions": [
                    {"field": "action", "pattern": "^x"},
                    {"field": "screen_name", "pattern": "^y"},
                ]
            }
        ],
    )
    assert reserved_catalog_columns(multi) == {"event_type", "time", "app_version", "screen_name"}


def test_reserved_catalog_columns_never_reserves_a_dotted_placeholders_base_column() -> None:
    """The name-format outage reached from the other direction, through a DOTTED placeholder.

    ``{event.category}`` is walked out of the ``event`` column's JSON, and
    ``generate_events`` assembles ``col.path`` keys only for columns that reached
    ``col_meta`` — i.e. that have a FieldDefinition. Subtracting the full key
    ``event.category`` from a set of TOP-LEVEL column names removes nothing, so
    ``event`` stayed reserved, catalog_sync skipped its FieldDefinition, and the
    scan died on the very message this function's docstring exists to prevent.
    Reverting to ``event_name_format_columns`` here turns this red.
    """
    from tripl.worker.tasks.metrics.tasks import reserved_catalog_columns

    config = ScanConfig(
        time_column="time",
        platform_column="event",
        event_name_format="{event.category}",
    )
    assert reserved_catalog_columns(config) == {"time"}

    # The base column, never a path segment: a group-rule column that merely
    # shares a name with a path SEGMENT stays reserved.
    segment = ScanConfig(
        time_column="time",
        event_name_format="{event.category}",
        event_group_rules=[{"conditions": [{"field": "category", "pattern": "^x"}]}],
    )
    assert reserved_catalog_columns(segment) == {"time", "category"}


def test_reserved_catalog_columns_survives_malformed_group_rules() -> None:
    """event_group_rules is a JSON column, so an older or hand-edited row must not crash a scan."""
    from tripl.worker.tasks.metrics.tasks import reserved_catalog_columns

    config = ScanConfig(
        time_column="event_time",
        event_group_rules=[
            "not-a-mapping",
            {"name": "no conditions key"},
            {"name": "conditions not a list", "conditions": {"field": "x"}},
            {"name": "condition not a mapping", "conditions": ["nope"]},
            {"name": "blank field", "conditions": [{"field": "   ", "pattern": "^x"}]},
            # A non-string field used to be coerced with str(), so null became the
            # literal reserved column "None" — which would then exempt a real
            # column of that name from plan-gap reporting (Copilot review, #72).
            {"name": "null field", "conditions": [{"field": None, "pattern": "^x"}]},
            {"name": "numeric field", "conditions": [{"field": 7, "pattern": "^x"}]},
            {"name": "no field key", "conditions": [{"pattern": "^x"}]},
            {"name": "good", "conditions": [{"field": "event_name", "pattern": "^x"}]},
        ],
    )
    assert reserved_catalog_columns(config) == {"event_time", "event_name"}


def test_ensure_event_type_skips_reserved_columns(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Reserved columns (app_version/platform/time) must not become catalog
    fields; ordinary columns still do."""
    from tripl.worker.tasks.metrics.generation import _ensure_event_type_with_fields

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        columns = [
            ColumnInfo(name="time", type_name="DateTime"),
            ColumnInfo(name="app_version", type_name="String"),
            ColumnInfo(name="platform", type_name="String"),
            ColumnInfo(name="screen", type_name="String"),
        ]
        et = _ensure_event_type_with_fields(
            session,
            config.project_id,
            "ReservedSkipPanel",
            columns,
            {"time", "app_version", "platform"},
        )
        assert {fd.name for fd in et.field_definitions} == {"screen"}


def test_grouped_event_type_lookup_is_scoped_to_the_main_plan(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Grouped collection must attribute volume to the MAIN plan's event types.

    A working branch deep-copies event types under the same names. Before
    the fix the lookup was keyed by name with no branch filter, so the
    branch copy won the dict: the main-branch series stopped at the last write
    (the detector then read it as "dropped to zero") and buckets carrying rows
    from both branches double-counted.
    """
    from tripl.models.plan_branch import BranchKind, PlanBranch
    from tripl.worker.tasks.metrics.tasks import main_plan_event_types_by_name

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        main = PlanBranch(
            id=uuid.uuid4(),
            project_id=config.project_id,
            name="main",
            kind=BranchKind.main.value,
        )
        feature = PlanBranch(
            id=uuid.uuid4(),
            project_id=config.project_id,
            name="feature/checkout-funnel",
            kind=BranchKind.working.value,
        )
        session.add_all([main, feature])
        session.flush()

        main_type = EventType(
            id=uuid.uuid4(),
            project_id=config.project_id,
            branch_id=main.id,
            name="Purchase",
            display_name="Purchase",
            description="",
        )
        # Same name, different branch — the deep copy a working branch makes.
        branch_type = EventType(
            id=uuid.uuid4(),
            project_id=config.project_id,
            branch_id=feature.id,
            name="Purchase",
            display_name="Purchase",
            description="",
        )
        session.add_all([main_type, branch_type])
        session.commit()

        by_name = main_plan_event_types_by_name(session, config.project_id)

        assert by_name["Purchase"].id == main_type.id
        assert branch_type.id not in {et.id for et in by_name.values()}
