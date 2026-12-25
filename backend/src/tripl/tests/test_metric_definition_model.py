"""Model-level tests for the MetricDefinition catalog entity."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project import Project
from tripl.tests._catalog_seed import add_event


def _project(session: Session) -> Project:
    project = Project(
        id=uuid.uuid4(),
        name="Metrics Project",
        slug=f"metrics-{uuid.uuid4().hex[:8]}",
        description="",
    )
    session.add(project)
    session.flush()
    return project


def test_fact_metric_roundtrips(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        project = _project(session)
        source = DataSource(
            name="warehouse",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add(source)
        session.flush()
        fact_table = FactTable(
            project_id=project.id,
            name="signups",
            display_name="Signups",
            data_source_id=source.id,
            sql="SELECT ts, user_id FROM signups",
            timestamp_column="ts",
        )
        session.add(fact_table)
        session.flush()
        fact_table_id = fact_table.id
        metric = MetricDefinition(
            project_id=project.id,
            name="signups_per_day",
            display_name="Signups / day",
            kind=MetricKind.fact,
            composition=MetricComposition.single,
            aggregation=MetricAggregation.count_distinct,
            fact_table_id=fact_table_id,
            unit="users",
            data_source_id=None,
            interval=ScanInterval.d1,
            breakdown_columns=["country", "plan"],
            breakdown_values_limit=10,
            app_version_column="app_version",
            platform_column="platform",
            config={
                "measure_column": None,
                "distinct_column": "user_id",
                "row_filters": ["exclude_test"],
            },
        )
        session.add(metric)
        session.commit()
        metric_id = metric.id

    with sync_session_factory() as session:
        loaded = session.get(MetricDefinition, metric_id)
        assert loaded is not None
        # Defaults applied.
        assert loaded.status == MetricStatus.draft
        assert loaded.reviewed is False
        assert loaded.anomaly_detection_enabled is True
        assert loaded.color == "#6366f1"
        assert loaded.order == 0
        # Kind-specific fields.
        assert loaded.kind == MetricKind.fact
        assert loaded.composition == MetricComposition.single
        assert loaded.aggregation == MetricAggregation.count_distinct
        assert loaded.fact_table_id == fact_table_id
        assert loaded.breakdown_columns == ["country", "plan"]
        assert loaded.config["distinct_column"] == "user_id"
        assert loaded.config["row_filters"] == ["exclude_test"]


def test_sql_metric_roundtrips(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        project = _project(session)
        metric = MetricDefinition(
            project_id=project.id,
            name="revenue",
            display_name="Revenue",
            kind=MetricKind.sql,
            unit="$",
            interval=ScanInterval.h1,
            config={
                "metric_sql": "SELECT sum(amount) AS value FROM orders",
                "time_column": "created_at",
            },
        )
        session.add(metric)
        session.commit()
        metric_id = metric.id

    with sync_session_factory() as session:
        loaded = session.get(MetricDefinition, metric_id)
        assert loaded is not None
        assert loaded.kind == MetricKind.sql
        assert loaded.aggregation is None
        assert loaded.config["metric_sql"].startswith("SELECT sum(amount)")


def test_event_composition_metric_roundtrips(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        project = _project(session)
        num_event = add_event(session, project.id).id
        den_event = add_event(session, project.id).id
        metric = MetricDefinition(
            project_id=project.id,
            name="purchase_per_view",
            display_name="Purchase / view",
            kind=MetricKind.event_composition,
            composition=MetricComposition.ratio,
            numerator_event_id=num_event,
            denominator_event_id=den_event,
        )
        session.add(metric)
        session.commit()
        metric_id = metric.id

    with sync_session_factory() as session:
        loaded = session.get(MetricDefinition, metric_id)
        assert loaded is not None
        assert loaded.kind == MetricKind.event_composition
        assert loaded.composition == MetricComposition.ratio
        assert loaded.numerator_event_id == num_event
        assert loaded.denominator_event_id == den_event
        assert loaded.data_source_id is None
        # Empty JSON config default.
        assert loaded.config == {}
        assert loaded.breakdown_columns == []


def test_name_unique_per_project(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        project = _project(session)
        session.add(
            MetricDefinition(
                project_id=project.id,
                name="dup",
                display_name="Dup",
                kind=MetricKind.sql,
            )
        )
        session.commit()
        session.add(
            MetricDefinition(
                project_id=project.id,
                name="dup",
                display_name="Dup 2",
                kind=MetricKind.sql,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_same_name_allowed_across_projects(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        project_a = _project(session)
        project_b = _project(session)
        session.add_all(
            [
                MetricDefinition(
                    project_id=project_a.id,
                    name="shared",
                    display_name="Shared A",
                    kind=MetricKind.sql,
                ),
                MetricDefinition(
                    project_id=project_b.id,
                    name="shared",
                    display_name="Shared B",
                    kind=MetricKind.sql,
                ),
            ]
        )
        session.commit()
        rows = (
            session.execute(select(MetricDefinition).where(MetricDefinition.name == "shared"))
            .scalars()
            .all()
        )
        assert len(rows) == 2
