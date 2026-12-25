"""Rows a sync test needs around the values it is about.

Not a test module. Every factory adds its row, flushes it before returning, and
takes any column as a keyword, so a test names only the values it asserts on.
Events and event types come from ``_catalog_seed``.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig

type Columns = Mapping[str, Any]

# What each channel's sender refuses to work without. Secrets are stored
# encrypted; in tests the crypto layer is a passthrough, so these are plain text.
_CHANNEL_COLUMNS: dict[str, dict[str, Any]] = {
    "slack": {"webhook_url_encrypted": "https://hooks.slack.com/services/T/B/sim"},
    "telegram": {"bot_token_encrypted": "123456:ABC_def", "chat_id": "-100123"},
    "webhook": {"target_url_encrypted": "https://example.com/hook"},
    "email": {"email_recipients": "ops@example.com"},
    "jira": {
        "jira_base_url": "https://example.atlassian.net",
        "jira_auth_email": "alice@example.com",
        "jira_api_token_encrypted": "api-token-1",
        "jira_project_key": "ENG",
        "jira_issue_type": "Task",
    },
    "linear": {"linear_api_key_encrypted": "lin_api_xyz", "linear_team_id": "team-eng-1"},
}


def _add[RowT: Base](session: Session, row: RowT) -> RowT:
    session.add(row)
    session.flush()
    return row


def make_project(session: Session, **columns: Any) -> Project:
    tag = uuid.uuid4().hex[:8]
    defaults = {"name": f"Project {tag}", "slug": f"project-{tag}", "description": ""}
    return _add(session, Project(id=uuid.uuid4(), **{**defaults, **columns}))


def make_source(session: Session, **columns: Any) -> DataSource:
    defaults = {
        "name": f"Source {uuid.uuid4().hex[:8]}",
        "db_type": "clickhouse",
        "host": "localhost",
        "port": 8123,
        "database_name": "default",
        "username": "default",
        "password_encrypted": "",
    }
    return _add(session, DataSource(id=uuid.uuid4(), **{**defaults, **columns}))


def make_scan(session: Session, project: Project, source: DataSource, **columns: Any) -> ScanConfig:
    defaults = {
        "name": "Runtime Scan",
        "base_query": "SELECT * FROM events",
        "time_column": "created_at",
        "cardinality_threshold": 100,
        "interval": "1h",
    }
    return _add(
        session,
        ScanConfig(
            id=uuid.uuid4(),
            project_id=project.id,
            data_source_id=source.id,
            **{**defaults, **columns},
        ),
    )


@dataclass(frozen=True)
class AlertWorld:
    """Everything an alert delivery points at."""

    project: Project
    scan: ScanConfig
    destination: AlertDestination
    rule: AlertRule


def make_alert_world(
    session: Session,
    *,
    channel: str,
    project: Columns | None = None,
    scan: Columns | None = None,
    destination: Columns | None = None,
    rule: Columns | None = None,
) -> AlertWorld:
    """An enabled ``channel`` destination with one rule, over a fresh project's scan."""
    project_row = make_project(session, **(project or {}))
    scan_row = make_scan(session, project_row, make_source(session), **(scan or {}))
    destination_row = _add(
        session,
        AlertDestination(
            id=uuid.uuid4(),
            project_id=project_row.id,
            **{
                "type": channel,
                "name": f"Ops {channel}",
                "enabled": True,
                **_CHANNEL_COLUMNS[channel],
                **(destination or {}),
            },
        ),
    )
    rule_row = _add(
        session,
        AlertRule(
            id=uuid.uuid4(),
            destination_id=destination_row.id,
            **{"name": "Main Rule", "enabled": True, "message_format": "plain", **(rule or {})},
        ),
    )
    return AlertWorld(project_row, scan_row, destination_row, rule_row)


def make_delivery(
    session: Session, world: AlertWorld, *, items: Sequence[Columns] = ({},), **columns: Any
) -> AlertDelivery:
    """A pending delivery of ``world``'s rule carrying one row per entry of ``items``."""
    defaults = {
        "channel": world.destination.type,
        "status": "pending",
        "matched_count": len(items),
        "payload_snapshot": {},
    }
    delivery = _add(
        session,
        AlertDelivery(
            id=uuid.uuid4(),
            project_id=world.project.id,
            scan_config_id=world.scan.id,
            destination_id=world.destination.id,
            rule_id=world.rule.id,
            **{**defaults, **columns},
        ),
    )
    item_defaults = {
        "scope_type": "event",
        "scope_ref": "event-1",
        "scope_name": "purchase:success",
        "bucket": datetime(2026, 4, 11, 9, tzinfo=UTC),
        "direction": "drop",
        "actual_count": 10,
        "expected_count": 20,
        "absolute_delta": 10,
        "percent_delta": 50,
    }
    session.add_all(
        AlertDeliveryItem(id=uuid.uuid4(), delivery_id=delivery.id, **{**item_defaults, **item})
        for item in items
    )
    session.flush()
    return delivery


def seed_delivery(
    sessions: sessionmaker[Session],
    *,
    channel: str,
    project: Columns | None = None,
    scan: Columns | None = None,
    destination: Columns | None = None,
    rule: Columns | None = None,
    items: Sequence[Columns] = ({},),
    **columns: Any,
) -> str:
    """Commit one delivery with its whole world and return the id the send task takes."""
    with sessions() as session:
        world = make_alert_world(
            session,
            channel=channel,
            project=project,
            scan=scan,
            destination=destination,
            rule=rule,
        )
        delivery = make_delivery(session, world, items=items, **columns)
        session.commit()
        return str(delivery.id)
