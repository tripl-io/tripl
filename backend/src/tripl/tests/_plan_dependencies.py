"""A plan whose entities depend on one another."""

import uuid
from dataclasses import dataclass

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_filter import AlertRuleFilter
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.project import Project
from tripl.models.variable_value import VariableValue
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id
from tripl.tests.conftest import TestSessionLocal


@dataclass
class Seeded:
    slug: str
    project_id: uuid.UUID
    track: uuid.UUID
    screen: uuid.UUID
    amount: uuid.UUID
    cart_id: uuid.UUID
    user_ref: uuid.UUID
    purchase: uuid.UUID
    refund: uuid.UUID
    variable: uuid.UUID
    relation: uuid.UUID
    composition_metric: uuid.UUID
    ratio_metric: uuid.UUID
    type_metric: uuid.UUID
    sql_metric: uuid.UUID
    literal_sql_metric: uuid.UUID
    fact_metric: uuid.UUID
    fact_orders: uuid.UUID
    fact_quoted: uuid.UUID
    rule_event: uuid.UUID
    rule_type: uuid.UUID
    rule_metric: uuid.UUID


async def _post(client: AsyncClient, url: str, body: dict[str, object]) -> dict[str, object]:
    resp = await client.post(url, json=body)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert isinstance(data, dict)
    return data


async def seed_dependency_plan(client: AsyncClient, slug: str) -> Seeded:
    """A small plan with one of every reference the dependency graph reads."""
    await _post(client, "/api/v1/projects", {"name": slug, "slug": slug, "description": ""})
    base = f"/api/v1/projects/{slug}"
    track = str(
        (await _post(client, f"{base}/event-types", {"name": "track", "display_name": "T"}))["id"]
    )
    screen = str(
        (await _post(client, f"{base}/event-types", {"name": "screen", "display_name": "S"}))["id"]
    )
    amount = str(
        (
            await _post(
                client,
                f"{base}/event-types/{track}/fields",
                {"name": "amount", "display_name": "Amount", "field_type": "number"},
            )
        )["id"]
    )
    cart_id = str(
        (
            await _post(
                client,
                f"{base}/event-types/{track}/fields",
                {"name": "cart_id", "display_name": "Cart", "field_type": "string"},
            )
        )["id"]
    )
    user_ref = str(
        (
            await _post(
                client,
                f"{base}/event-types/{screen}/fields",
                {"name": "user_ref", "display_name": "User", "field_type": "string"},
            )
        )["id"]
    )
    variable = str((await _post(client, f"{base}/properties", {"name": "cart"}))["id"])
    purchase = str(
        (
            await _post(
                client,
                f"{base}/events",
                {
                    "event_type_id": track,
                    "name": "purchase",
                    "metric_breakdown_columns": ["amount"],
                    "field_values": [{"field_definition_id": cart_id, "value": "${cart}"}],
                },
            )
        )["id"]
    )
    refund = str(
        (await _post(client, f"{base}/events", {"event_type_id": track, "name": "refund"}))["id"]
    )
    relation = str(
        (
            await _post(
                client,
                f"{base}/relations",
                {
                    "source_event_type_id": track,
                    "target_event_type_id": screen,
                    "source_field_id": cart_id,
                    "target_field_id": user_ref,
                },
            )
        )["id"]
    )

    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == slug))
        assert project_id is not None
        main_branch_id = await ensure_main_branch_id(session, project_id)
        session.add(
            VariableValue(
                project_id=project_id,
                branch_id=main_branch_id,
                variable_id=uuid.UUID(variable),
                event_id=uuid.UUID(purchase),
                field_definition_id=uuid.UUID(cart_id),
                source_column="cart_id",
                value_kind="low",
                observed_count=3,
                values=["a", "b"],
            )
        )

        def metric(name: str, kind: str, **extra: object) -> MetricDefinition:
            return MetricDefinition(
                id=uuid.uuid4(),
                project_id=project_id,
                name=name,
                display_name=name.replace("_", " ").title(),
                kind=kind,
                status="active",
                interval="1h",
                **extra,
            )

        fact_orders = FactTable(
            id=uuid.uuid4(),
            project_id=project_id,
            name="orders",
            display_name="Orders",
            sql="SELECT ts, amount_total, user_id FROM orders -- amount lives elsewhere",
            timestamp_column="ts",
            columns=[
                {"name": "ts", "type": "timestamp"},
                {"name": "amount_total", "type": "number"},
            ],
        )
        fact_quoted = FactTable(
            id=uuid.uuid4(),
            project_id=project_id,
            name="payments",
            display_name="Payments",
            sql='SELECT ts, "amount" FROM payments',
            timestamp_column="ts",
            columns=[],
        )
        session.add_all([fact_orders, fact_quoted])
        await session.flush()
        composition = metric(
            "purchases",
            "event_composition",
            composition="single",
            numerator_event_id=uuid.UUID(purchase),
            breakdown_columns=["amount"],
            config={},
        )
        ratio = metric(
            "refund_rate",
            "event_composition",
            composition="ratio",
            numerator_event_id=uuid.UUID(refund),
            denominator_event_id=uuid.UUID(purchase),
            config={},
        )
        type_level = metric(
            "track_volume",
            "event_composition",
            composition="single",
            numerator_event_type_id=uuid.UUID(track),
            config={},
        )
        sql_metric = metric(
            "revenue_sql",
            "sql",
            config={"metric_sql": "SELECT ts AS bucket, sum(t.amount) AS value FROM orders t"},
        )
        literal_sql = metric(
            "notes_sql",
            "sql",
            config={
                "metric_sql": "SELECT ts AS bucket, count(*) AS value FROM n WHERE k = 'amount'"
            },
        )
        fact_metric = metric(
            "order_total",
            "fact",
            fact_table_id=fact_orders.id,
            config={"measure_column": "amount_total"},
        )
        session.add_all([composition, ratio, type_level, sql_metric, literal_sql, fact_metric])
        destination = AlertDestination(
            project_id=project_id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        session.add(destination)
        await session.flush()

        def rule(name: str, field: str, value: uuid.UUID | str) -> AlertRule:
            created = AlertRule(
                id=uuid.uuid4(),
                destination_id=destination.id,
                name=name,
                enabled=True,
                min_percent_delta=0,
                min_absolute_delta=0,
                min_expected_count=0,
                cooldown_minutes=60,
            )
            session.add(created)
            session.add(
                AlertRuleFilter(
                    rule_id=created.id, field=field, operator="in", values=[str(value)], position=0
                )
            )
            return created

        rule_event = rule("Purchase watch", "event", purchase)
        rule_type = rule("Track watch", "event_type", track)
        rule_metric = rule("Purchases metric watch", "metric", composition.id)
        await session.commit()

        return Seeded(
            slug=slug,
            project_id=project_id,
            track=uuid.UUID(track),
            screen=uuid.UUID(screen),
            amount=uuid.UUID(amount),
            cart_id=uuid.UUID(cart_id),
            user_ref=uuid.UUID(user_ref),
            purchase=uuid.UUID(purchase),
            refund=uuid.UUID(refund),
            variable=uuid.UUID(variable),
            relation=uuid.UUID(relation),
            composition_metric=composition.id,
            ratio_metric=ratio.id,
            type_metric=type_level.id,
            sql_metric=sql_metric.id,
            literal_sql_metric=literal_sql.id,
            fact_metric=fact_metric.id,
            fact_orders=fact_orders.id,
            fact_quoted=fact_quoted.id,
            rule_event=rule_event.id,
            rule_type=rule_type.id,
            rule_metric=rule_metric.id,
        )
