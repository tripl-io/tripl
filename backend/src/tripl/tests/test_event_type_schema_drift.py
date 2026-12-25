"""Drift between an event type and the columns a scan observed."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import ColumnInfo, FieldContractViolation
from tripl.models.event_type import EventType
from tripl.models.scan_config import ScanConfig
from tripl.models.schema_drift import SchemaDrift
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.tests._metrics_world import _create_scan_config
from tripl.worker.tasks.metrics import schema_drift as metrics_schema_drift


def _make_event_type_with_fields(
    session: Session,
    config: ScanConfig,
    *,
    fields: list[tuple[str, str]],
) -> EventType:
    from tripl.models.field_definition import FieldDefinition

    et = EventType(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name="drift_subject",
        display_name="Drift Subject",
        description="",
    )
    session.add(et)
    session.flush()
    for name, field_type in fields:
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=et.id,
                name=name,
                display_name=name,
                field_type=field_type,
                is_required=False,
                description="",
            )
        )
    session.flush()
    session.refresh(et)
    return et


def test_diff_event_type_schema_detects_three_drift_kinds(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(
            session,
            config,
            fields=[
                # Both auto-create types — type_changed only fires within {string,json}.
                ("payload", "string"),
                ("user_id", "string"),
                # User-curated type: must NOT trip type_changed even if observed mismatches.
                ("amount", "number"),
                # Declared but no longer observed → missing_field.
                ("legacy", "string"),
            ],
        )
        columns = [
            # Same column, but now CH reports JSON → type_changed (string → json).
            ColumnInfo(name="payload", type_name="JSON"),
            # Unchanged.
            ColumnInfo(name="user_id", type_name="String"),
            # User-curated amount: CH still says String — must NOT drift.
            ColumnInfo(name="amount", type_name="String"),
            # Not declared yet → new_field.
            ColumnInfo(name="device_id", type_name="String"),
            # In skip set — ignored entirely.
            ColumnInfo(name="time", type_name="DateTime"),
        ]

        drift_items = metrics_schema_drift._diff_event_type_schema(
            et,
            columns,
            skip_columns={"time"},
        )

        triples = sorted((item["field_name"], item["drift_type"]) for item in drift_items)
        assert triples == [
            ("device_id", "new_field"),
            ("legacy", "missing_field"),
            ("payload", "type_changed"),
        ]

        metrics_schema_drift._upsert_schema_drifts(
            session,
            event_type_id=et.id,
            scan_config_id=config.id,
            drift_items=drift_items,
        )
        session.commit()

        from tripl.models.schema_drift import SchemaDrift

        rows = (
            session.execute(select(SchemaDrift).where(SchemaDrift.event_type_id == et.id))
            .scalars()
            .all()
        )
        assert len(rows) == 3
        first_detected_at = {row.field_name: row.detected_at for row in rows}

        # Re-running the diff/upsert must be idempotent (unique constraint
        # collapses duplicates onto detected_at refresh).
        metrics_schema_drift._upsert_schema_drifts(
            session,
            event_type_id=et.id,
            scan_config_id=config.id,
            drift_items=drift_items,
        )
        session.commit()
        # The factory is expire_on_commit=False, so the identity map would hand
        # back the pre-conflict attribute values without this.
        session.expire_all()
        rows = (
            session.execute(select(SchemaDrift).where(SchemaDrift.event_type_id == et.id))
            .scalars()
            .all()
        )
        assert len(rows) == 3
        # What the ON CONFLICT branch actually assigns: the provenance every
        # consumer filters on survives the re-upsert, and detected_at moves on so
        # the drift reads as seen again rather than as stale.
        assert {row.scan_config_id for row in rows} == {config.id}
        assert all(row.detected_at > first_detected_at[row.field_name] for row in rows)


def test_diff_event_type_schema_ignores_columns_this_event_type_never_fills(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A grouped scan hands every event type the whole table's column list.

    The cardinality results it passes alongside are already scoped to that
    type's rows, so a column with count 0 held nothing here — reporting it as
    `new_field` says "your plan is missing a field" about a column this event
    does not use. The demo produced ~24 such rows per scan.

    An undeclared column that DOES carry data is a genuine plan gap and must
    still drift, which is the other half of this test.
    """
    from tripl.core.analyzers.cardinality import CardinalityResult

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(session, config, fields=[("screen_name", "string")])
        columns = [
            ColumnInfo(name="screen_name", type_name="String"),
            # Belongs to a different event type in the same flat table: always
            # NULL for these rows.
            ColumnInfo(name="amount", type_name="Float64"),
            # Undeclared AND populated — a real gap.
            ColumnInfo(name="device_id", type_name="String"),
        ]
        results = {
            "screen_name": CardinalityResult(
                column=columns[0], is_low=True, count=3, sample_values=["home"]
            ),
            # count excludes NULLs, so 0 == "no value in any row of this group".
            "amount": CardinalityResult(column=columns[1], is_low=True, count=0, sample_values=[]),
            "device_id": CardinalityResult(
                column=columns[2], is_low=True, count=2, sample_values=["ios-42"]
            ),
        }

        drift_items = metrics_schema_drift._diff_event_type_schema(
            et,
            columns,
            skip_columns=set(),
            cardinality_results=results,
        )

        reported = sorted((item["field_name"], item["drift_type"]) for item in drift_items)
        assert reported == [("device_id", "new_field")]


def test_diff_event_type_schema_still_reports_when_it_has_no_cardinality_evidence(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """No results passed means no evidence — report as before rather than guess.

    Pins that the emptiness filter never silences a caller that simply does not
    supply cardinality (the ungrouped path).
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(session, config, fields=[("screen_name", "string")])
        columns = [
            ColumnInfo(name="screen_name", type_name="String"),
            ColumnInfo(name="amount", type_name="Float64"),
        ]

        drift_items = metrics_schema_drift._diff_event_type_schema(et, columns, skip_columns=set())

        assert sorted(item["field_name"] for item in drift_items) == ["amount"]


def test_diff_event_type_schema_does_not_call_a_reserved_column_missing(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A declared field whose column is RESERVED must not read as "it vanished".

    Regression: reserving event-group-rule columns removed
    them from `observed`, and the missing_field branch then reported every
    declared field of the same name — production groups on `action` AND declares
    `action` on the same event type, so the first scan after deploy raised a
    false "missing_field action" alert. Reserved means "not catalog-managed",
    which is neither new nor missing.
    """
    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(
            session,
            config,
            fields=[("action", "string"), ("really_gone", "string")],
        )
        columns = [ColumnInfo(name="screen_name", type_name="String")]

        drift_items = metrics_schema_drift._diff_event_type_schema(
            et,
            columns,
            # What reserved_catalog_columns now yields for a grouped scan.
            skip_columns={"action", "event_time"},
        )

        reported = sorted((item["field_name"], item["drift_type"]) for item in drift_items)
        # `screen_name` is genuinely undeclared, `really_gone` genuinely vanished,
        # and `action` is neither.
        assert reported == [("really_gone", "missing_field"), ("screen_name", "new_field")]


def test_diff_event_type_schema_attaches_sample_value(
    sync_session_factory: sessionmaker[Session],
) -> None:
    from tripl.core.analyzers.cardinality import CardinalityResult

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(
            session,
            config,
            fields=[("payload", "string")],  # declared as string, observed as JSON
        )
        columns = [
            ColumnInfo(name="payload", type_name="JSON"),
            ColumnInfo(name="device_id", type_name="String"),
        ]
        results = {
            "payload": CardinalityResult(
                column=columns[0],
                is_low=True,
                count=1,
                sample_values=['{"k": 1}', '{"k": 2}'],
            ),
            "device_id": CardinalityResult(
                column=columns[1],
                is_low=False,
                count=100,
                sample_values=["", "ios-42", "android-7"],
            ),
        }

        drift_items = metrics_schema_drift._diff_event_type_schema(
            et,
            columns,
            skip_columns=set(),
            cardinality_results=results,
        )
        by_kind = {(item["field_name"], item["drift_type"]): item for item in drift_items}

        # new_field with a sample — the first empty string in sample_values is skipped.
        assert by_kind[("device_id", "new_field")]["sample_value"] == "ios-42"
        # type_changed pulls the first non-empty sample for the same column.
        assert by_kind[("payload", "type_changed")]["sample_value"] == '{"k": 1}'

        metrics_schema_drift._upsert_schema_drifts(
            session,
            event_type_id=et.id,
            scan_config_id=config.id,
            drift_items=drift_items,
        )
        session.commit()

        persisted = (
            session.execute(select(SchemaDrift).where(SchemaDrift.event_type_id == et.id))
            .scalars()
            .all()
        )
        by_persisted_kind = {(d.field_name, d.drift_type): d for d in persisted}
        assert by_persisted_kind[("device_id", "new_field")].sample_value == "ios-42"
        assert by_persisted_kind[("payload", "type_changed")].sample_value == '{"k": 1}'


def test_field_contract_violations_are_upserted_as_schema_drifts(
    sync_session_factory: sessionmaker[Session],
) -> None:
    adapter = FakeWarehouse(
        contract_violations=[
            FieldContractViolation(
                field_name="status",
                drift_type="enum_violation",
                bad_count=2,
                total_count=10,
                bad_rate=0.2,
                threshold=0.0,
                sample_value="beta",
            ),
            FieldContractViolation(
                field_name="user_id",
                drift_type="required_null_violation",
                bad_count=3,
                total_count=10,
                bad_rate=0.3,
                threshold=0.1,
                sample_value="<NULL>",
            ),
            FieldContractViolation(
                field_name="sku",
                drift_type="regex_violation",
                bad_count=1,
                total_count=10,
                bad_rate=0.1,
                threshold=0.0,
                sample_value="bad",
            ),
            FieldContractViolation(
                field_name="amount",
                drift_type="range_violation",
                bad_count=1,
                total_count=10,
                bad_rate=0.1,
                threshold=0.05,
                sample_value="999",
            ),
        ],
    )

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(
            session,
            config,
            fields=[
                ("status", "enum"),
                ("user_id", "string"),
                ("sku", "string"),
                ("amount", "number"),
                ("ignored", "string"),
            ],
        )
        by_name = {field.name: field for field in et.field_definitions}
        by_name["status"].enum_options = ["active"]
        by_name["user_id"].is_required = True
        by_name["user_id"].contract_required_max_null_rate = 0.1
        by_name["sku"].contract_regex = r"^sku-\d+$"
        by_name["amount"].contract_min_value = 0
        by_name["amount"].contract_max_value = 100
        by_name["amount"].contract_max_bad_rate = 0.05
        session.commit()

        outcome = metrics_schema_drift._detect_field_contract_violations(
            session,
            adapter=adapter,
            event_type=et,
            base_query=config.base_query,
            columns=[
                ColumnInfo(name="status", type_name="String"),
                ColumnInfo(name="user_id", type_name="String"),
                ColumnInfo(name="sku", type_name="String"),
                ColumnInfo(name="amount", type_name="Float64"),
                ColumnInfo(name="time", type_name="DateTime"),
            ],
            skip_columns={"time"},
            scan_config_id=config.id,
            time_column="time",
            time_from=datetime(2026, 1, 1, tzinfo=UTC),
            time_to=datetime(2026, 1, 2, tzinfo=UTC),
            group_column="event_type",
            group_value="purchase",
        )
        session.commit()

        # Two numbers now, not one: a contract that could not be EVALUATED used
        # to report the same 0 as a contract that was evaluated and met, so the
        # count alone could not tell "nothing is wrong" from "nothing was
        # checked". Assert both, or this stops pinning the distinction.
        assert outcome.violations_detected == 4
        assert outcome.checks_failed == 0
        [call] = adapter.calls_to("validate_field_contracts")
        assert call["group_value"] == "purchase"
        assert sorted(item.drift_type for item in call["expectations"]) == [
            "enum_violation",
            "range_violation",
            "regex_violation",
            "required_null_violation",
        ]

        rows = (
            session.execute(select(SchemaDrift).where(SchemaDrift.event_type_id == et.id))
            .scalars()
            .all()
        )
        by_kind = {(row.field_name, row.drift_type): row for row in rows}
        assert by_kind[("status", "enum_violation")].declared_type == "enum"
        assert "bad_rate=20.00%" in by_kind[("status", "enum_violation")].observed_type
        assert by_kind[("user_id", "required_null_violation")].sample_value == "<NULL>"
        assert by_kind[("sku", "regex_violation")].sample_value == "bad"
        assert by_kind[("amount", "range_violation")].sample_value == "999"


def test_cleanup_schema_drifts_prunes_only_expired_rows(
    sync_session_factory: sessionmaker[Session],
) -> None:
    from tripl.core.drift_activity import DRIFT_RETENTION_DAYS
    from tripl.worker.tasks import maintenance

    with sync_session_factory() as session:
        config = _create_scan_config(session)
        et = _make_event_type_with_fields(session, config, fields=[("x", "string")])

        now = datetime.now(UTC)
        fresh = SchemaDrift(
            id=uuid.uuid4(),
            event_type_id=et.id,
            scan_config_id=config.id,
            field_name="fresh",
            drift_type="new_field",
            observed_type="String",
            declared_type=None,
            sample_value="hi",
            detected_at=now - timedelta(days=1),
        )
        stale = SchemaDrift(
            id=uuid.uuid4(),
            event_type_id=et.id,
            scan_config_id=config.id,
            field_name="stale",
            drift_type="new_field",
            observed_type="String",
            declared_type=None,
            sample_value="bye",
            detected_at=now - timedelta(days=DRIFT_RETENTION_DAYS + 5),
        )
        session.add_all([fresh, stale])
        session.commit()

    result = maintenance.cleanup_schema_drifts.run()
    assert result["deleted"] == 1

    with sync_session_factory() as session:
        rows = session.execute(select(SchemaDrift)).scalars().all()
        assert [r.field_name for r in rows] == ["fresh"]
