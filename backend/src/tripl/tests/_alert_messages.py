"""Checks and seeds for the text of an alert message."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

import tripl.worker.app  # noqa: F401
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricKind, MetricStatus
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.schemas.alerting import SimulatedRuleFiring
from tripl.services.alerting.alerting_rendering import render_firing_item

_MDV2_RESERVED = set("_*[]()~`>#+-=|{}.!\\")


def _assert_strict_markdownv2(text: str) -> None:
    """Fail on anything Telegram would refuse with "can't parse entities".

    Outside a link URL every reserved character must be backslash-escaped,
    except the markup this renderer emits: ``*`` bold pairs, ``[label](url)``
    and the default templates' `` `code` `` spans. Inside the URL only ``)`` and
    ``\\`` must be; inside a code span only `` ` `` and ``\\``.
    """
    bold_open = False
    in_label = False
    in_code = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            assert index + 1 < len(text), "dangling backslash"
            index += 2
            continue
        if char == "`":
            in_code = not in_code
        elif in_code:
            pass
        elif char == "*":
            bold_open = not bold_open
        elif char == "[" and not in_label:
            in_label = True
        elif char == "]" and in_label:
            assert text[index + 1] == "(", f"label not followed by a URL at {index}"
            in_label = False
            index += 2
            while text[index] != ")":
                assert text[index] != "\\" or text[index + 1] in ")\\", "bad URL escape"
                index += 2 if text[index] == "\\" else 1
        else:
            assert char not in _MDV2_RESERVED, f"unescaped {char!r} at {index}: {text!r}"
        index += 1
    assert not bold_open, "unbalanced bold"
    assert not in_label, "unclosed link label"
    assert not in_code, "unclosed code span"


_BUCKET = datetime(2026, 8, 4, 19, tzinfo=UTC)


def _pair(
    *,
    scope_type: str,
    scope_name: str,
    drift_field: str | None = None,
    drift_type: str | None = None,
    sample_value: str | None = None,
    actual_count: float = 1,
    expected_count: float = 0,
    absolute_delta: float = 1,
    percent_delta: float = 0.0,
    event_id: uuid.UUID | None = None,
    window_from: datetime | None = None,
) -> tuple[AlertDeliveryItem, SimulatedRuleFiring]:
    """One firing described twice: as a delivered row, and as a replayed one.

    Every field the two models share is set from the same argument — including
    ``window_from``, which both of them carry — so any difference in the
    rendered text is the two renderers disagreeing and cannot be the fixture
    feeding them different facts.
    """
    shared = {
        "scope_type": scope_type,
        "scope_ref": "scope-ref",
        "scope_name": scope_name,
        "event_id": event_id,
        "event_type_id": None,
        "drift_field": drift_field,
        "drift_type": drift_type,
        "sample_value": sample_value,
        "bucket": _BUCKET,
        # The window's START, where there is one; ``bucket`` is its end. Only a
        # release regression has one, so it defaults to None and every other
        # scope below leaves it there. It is shared rather than set on the item
        # alone because ``SimulatedRuleFiring`` grew the field in
        # the replay loads ``ReleaseRegression`` rows, which
        # record both ends of the rollout overlap. Giving it to one side only
        # would fake a divergence the renderers no longer have.
        "window_from": window_from,
        "direction": "spike",
        "actual_count": actual_count,
        "expected_count": expected_count,
        "absolute_delta": absolute_delta,
        "percent_delta": percent_delta,
    }
    item = AlertDeliveryItem(id=uuid.uuid4(), delivery_id=uuid.uuid4(), **shared)
    firing = SimulatedRuleFiring(anomaly_id=uuid.uuid4(), **shared)
    return item, firing


def _previewed(firing: SimulatedRuleFiring, *, message_format: str, items_template: str) -> str:
    return render_firing_item(firing, message_format=message_format, items_template=items_template)


# A fixed "now" so the seven-day window and the rows placed either side of it are
# stated as dates rather than as offsets from whenever the suite happens to run.
_NOW = datetime(2026, 9, 14, 9, tzinfo=UTC)


def _seed_digest_project(session: Session, *, name: str) -> tuple[Project, ScanConfig]:
    """A project with one scan config — the two anchors the digest reads from."""
    project = Project(
        id=uuid.uuid4(),
        name=name,
        slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    scan = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name=f"{name} scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    session.add_all([project, data_source, scan])
    session.commit()
    return project, scan


def _add_catalog_metric(
    session: Session, project: Project, *, display_name: str
) -> MetricDefinition:
    """One catalog metric. Its ``display_name`` is what the digest must print.

    ``name`` is deliberately different from ``display_name`` so a line built
    from the wrong column is visible rather than coincidentally right.
    """
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name=display_name.lower().replace(" ", "_"),
        display_name=display_name,
        kind=MetricKind.sql.value,
        config={},
        interval="1d",
        status=MetricStatus.active.value,
    )
    session.add(metric)
    session.commit()
    return metric


def _top_anomaly_lines(message: str) -> list[str]:
    lines = message.splitlines()
    if "Top anomalies:" not in lines:
        return []
    return lines[lines.index("Top anomalies:") + 1 :]
