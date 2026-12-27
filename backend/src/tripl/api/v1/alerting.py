import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Query

from tripl.api.audit import AuditDep
from tripl.api.deps import EditorUserDep, SessionDep
from tripl.models.alert_delivery import AlertDeliveryStatus
from tripl.models.alert_destination import AlertDestinationType
from tripl.models.anomaly_scope_override import RATCHET_SIGMA_CAP
from tripl.models.domain_enums import AlertInboxStatus, AnomalyDirection, MetricScopeType
from tripl.schemas.alert_owner import NotifyOwnersResponse
from tripl.schemas.alerting import (
    AlertDeliveryDetailResponse,
    AlertDeliveryListResponse,
    AlertDestinationCreate,
    AlertDestinationDraftTestRequest,
    AlertDestinationResponse,
    AlertDestinationTestResponse,
    AlertDestinationUpdate,
    AlertInboxActionRequest,
    AlertInboxActionResponse,
    AlertInboxBulkActionRequest,
    AlertInboxBulkActionResponse,
    AlertInboxGroupResponse,
    AlertInboxListResponse,
    AlertRuleCreate,
    AlertRuleResponse,
    AlertRuleSimulateResponse,
    AlertRuleUpdate,
    MonitorDetailResponse,
    MonitorMuteRequest,
    MonitorsSummaryResponse,
)
from tripl.schemas.pagination import Offset
from tripl.schemas.text_filters import FreeTextFilter
from tripl.services.alerting import (
    alert_owner_notify_service,
    alerting_deliveries,
    alerting_destinations,
    alerting_monitors,
    alerting_service,
    alerting_test_send,
)

router = APIRouter(prefix="/projects/{slug}", tags=["alerting"])


@router.get("/alert-destinations", response_model=list[AlertDestinationResponse])
async def list_alert_destinations(session: SessionDep, slug: str) -> list[AlertDestinationResponse]:
    return await alerting_destinations.list_destinations(session, slug)


@router.get("/monitors-summary", response_model=MonitorsSummaryResponse)
async def get_monitors_summary(session: SessionDep, slug: str) -> MonitorsSummaryResponse:
    return await alerting_monitors.get_monitors_summary(session, slug)


@router.post("/alert-destinations", response_model=AlertDestinationResponse, status_code=201)
async def create_alert_destination(
    session: SessionDep,
    slug: str,
    data: AlertDestinationCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertDestinationResponse:
    dest = await alerting_destinations.create_destination(session, slug, data)
    await audit("alert_destination.create", dest, payload=data)
    return dest


@router.get("/alert-destinations/{destination_id}", response_model=AlertDestinationResponse)
async def get_alert_destination(
    session: SessionDep, slug: str, destination_id: uuid.UUID
) -> AlertDestinationResponse:
    return await alerting_destinations.get_destination_response(session, slug, destination_id)


@router.patch("/alert-destinations/{destination_id}", response_model=AlertDestinationResponse)
async def update_alert_destination(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    data: AlertDestinationUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertDestinationResponse:
    dest = await alerting_destinations.update_destination(session, slug, destination_id, data)
    await audit("alert_destination.update", dest, payload=data.model_dump(exclude_unset=True))
    return dest


@router.delete("/alert-destinations/{destination_id}", status_code=204)
async def delete_alert_destination(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    # The delete returns the name from the row it loaded. Do not fetch it through
    # ``get_destination_response``, which also runs the delete-impact aggregates.
    name = await alerting_destinations.delete_destination(session, slug, destination_id)
    await audit("alert_destination.delete", target_id=destination_id, target_name=name)


@router.post(
    "/alert-destinations/test",
    response_model=AlertDestinationTestResponse,
)
async def test_alert_destination_draft(
    session: SessionDep,
    slug: str,
    data: AlertDestinationDraftTestRequest,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertDestinationTestResponse:
    """Send a test message using unsaved alert destination settings.

    Requires editor access. Pass ``destination_id`` to reuse stored secrets for
    blank fields. A stored Jira token or webhook header value is sent only to the
    host it was saved for. A failed send returns 200 with ``ok: false`` and
    ``error``. Returns 404 for an unknown destination and 422 if its type differs.
    """
    outcome = await alerting_test_send.send_draft_destination_test(session, slug, data)
    result = outcome.response
    await audit(
        "alert_destination.test",
        target_id=data.destination_id,
        target_name=outcome.destination_name,
        payload={
            "ok": result.ok,
            "error": result.error,
            "draft": True,
            "target_origin": outcome.target_origin,
        },
    )
    return result


@router.post(
    "/alert-destinations/{destination_id}/test",
    response_model=AlertDestinationTestResponse,
)
async def test_alert_destination(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertDestinationTestResponse:
    """Send a fixed test message through a saved alert destination.

    Requires editor access. A failed send returns 200 with ``ok: false`` and
    ``error``, not a 5xx. Returns 404 for an unknown destination. The test is
    recorded in the audit log and does not appear among alert deliveries.
    """
    # Capture the destination name from the send load before the network call
    # so the audit entry names what was tested without a redundant lookup.
    outcome = await alerting_test_send.send_destination_test(session, slug, destination_id)
    result = outcome.response
    await audit(
        "alert_destination.test",
        target_id=destination_id,
        target_name=outcome.destination_name,
        payload={"ok": result.ok, "error": result.error},
    )
    return result


@router.post(
    "/alert-destinations/{destination_id}/rules",
    response_model=AlertRuleResponse,
    status_code=201,
)
async def create_alert_rule(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    data: AlertRuleCreate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertRuleResponse:
    rule = await alerting_destinations.create_rule(session, slug, destination_id, data)
    await audit("alert_rule.create", rule, payload=data)
    return rule


@router.patch(
    "/alert-destinations/{destination_id}/rules/{rule_id}",
    response_model=AlertRuleResponse,
)
async def update_alert_rule(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
    data: AlertRuleUpdate,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertRuleResponse:
    rule = await alerting_destinations.update_rule(session, slug, destination_id, rule_id, data)
    await audit("alert_rule.update", rule, payload=data.model_dump(exclude_unset=True))
    return rule


@router.delete("/alert-destinations/{destination_id}/rules/{rule_id}", status_code=204)
async def delete_alert_rule(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> None:
    # Read the deleted rule's name from the project-scoped delete service. A
    # separate router lookup before project scoping would return different 404
    # messages for existing vs missing rule ids in another project (existence oracle).
    name = await alerting_destinations.delete_rule(session, slug, destination_id, rule_id)
    await audit("alert_rule.delete", target_id=rule_id, target_name=name)


@router.post(
    "/alert-destinations/{destination_id}/rules/{rule_id}/simulate",
    response_model=AlertRuleSimulateResponse,
)
async def simulate_alert_rule(
    session: SessionDep,
    slug: str,
    destination_id: uuid.UUID,
    rule_id: uuid.UUID,
    days: int = Query(7, ge=1, le=90),
    cooldown_minutes_override: int | None = Query(None, ge=0, le=10080),
    # Optional what-if overrides. An omitted one uses the draft's value, else the
    # rule's saved value.
    min_percent_delta_override: float | None = Query(None, ge=0),
    min_expected_count_override: float | None = Query(None, ge=0),
    # Overrides the project's detector threshold, which is not a rule field. It
    # filters anomalies already recorded, so it can only narrow the result.
    sigma_threshold_override: float | None = Query(None, gt=0, le=RATCHET_SIGMA_CAP),
    # The editor's unsaved edits, as the PATCH body Save would send. Omitted,
    # the replay is of the saved rule; given, of the saved rule with these laid
    # over it, validated as Save validates them and never written.
    draft: Annotated[AlertRuleUpdate | None, Body()] = None,
) -> AlertRuleSimulateResponse:
    return await alerting_service.simulate_rule(
        session,
        slug,
        destination_id,
        rule_id,
        days,
        cooldown_minutes_override=cooldown_minutes_override,
        min_percent_delta_override=min_percent_delta_override,
        min_expected_count_override=min_expected_count_override,
        sigma_threshold_override=sigma_threshold_override,
        draft=draft,
    )


def _reject_cursor_with_offset(cursor: str | None, offset: int) -> None:
    # A cursor already says where the page starts; an offset on top of it
    # would be a second, conflicting answer.
    if cursor is not None and offset:
        raise HTTPException(status_code=422, detail="cursor and offset are mutually exclusive")


@router.get("/alert-deliveries", response_model=AlertDeliveryListResponse)
async def list_alert_deliveries(
    session: SessionDep,
    slug: str,
    # Typed as enums (matching native Postgres enum columns) so invalid values
    # return 422 at validation instead of failing in the DB driver.
    status: AlertDeliveryStatus | None = None,
    channel: AlertDestinationType | None = None,
    destination_id: uuid.UUID | None = None,
    rule_id: uuid.UUID | None = None,
    scan_config_id: uuid.UUID | None = None,
    # The page nests deliveries under their incident, so it fetches them one
    # incident at a time; `ungrouped` reaches the rows that have no incident,
    # which no value of `correlation_group_id` can select.
    correlation_group_id: uuid.UUID | None = None,
    ungrouped: bool = False,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    offset: Offset = 0,
    limit: int = Query(50, ge=1, le=200),
    # Keyset continuation from a previous page's `next_cursor`.
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> AlertDeliveryListResponse:
    _reject_cursor_with_offset(cursor, offset)
    # Contradictory by construction: a delivery with an item in the group
    # necessarily has an item WITH a group, which `ungrouped` excludes, so the
    # pair can only ever return zero rows. Rejecting it is the difference between
    # "you asked for something impossible" and "there is nothing here" — which
    # read identically to a caller holding an empty list.
    if correlation_group_id is not None and ungrouped:
        raise HTTPException(
            status_code=422,
            detail="correlation_group_id and ungrouped are mutually exclusive",
        )
    return await alerting_deliveries.list_deliveries(
        session,
        slug,
        status=status,
        channel=channel,
        destination_id=destination_id,
        rule_id=rule_id,
        scan_config_id=scan_config_id,
        correlation_group_id=correlation_group_id,
        ungrouped=ungrouped,
        date_from=date_from,
        date_to=date_to,
        offset=offset,
        limit=limit,
        cursor=cursor,
    )


@router.get("/alert-deliveries/{delivery_id}", response_model=AlertDeliveryDetailResponse)
async def get_alert_delivery(
    session: SessionDep, slug: str, delivery_id: uuid.UUID
) -> AlertDeliveryDetailResponse:
    return await alerting_deliveries.get_delivery(session, slug, delivery_id)


@router.post(
    "/alert-deliveries/{delivery_id}/retry",
    response_model=AlertDeliveryDetailResponse,
)
async def retry_alert_delivery(
    session: SessionDep,
    slug: str,
    delivery_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertDeliveryDetailResponse:
    delivery = await alerting_deliveries.retry_delivery(session, slug, delivery_id)
    await audit("alert_delivery.retry", target_id=delivery.id, target_name=delivery.rule_name)
    return delivery


@router.get("/monitors/{rule_id}", response_model=MonitorDetailResponse)
async def get_monitor(session: SessionDep, slug: str, rule_id: uuid.UUID) -> MonitorDetailResponse:
    return await alerting_monitors.get_monitor(session, slug, rule_id)


@router.post("/monitors/{rule_id}/mute", response_model=MonitorDetailResponse)
async def mute_monitor(
    session: SessionDep,
    slug: str,
    rule_id: uuid.UUID,
    data: MonitorMuteRequest,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MonitorDetailResponse:
    monitor = await alerting_monitors.mute_monitor(session, slug, rule_id, data.muted_until)
    await audit(
        "alert_rule.mute",
        target_id=monitor.rule_id,
        target_name=monitor.rule_name,
        payload=data.model_dump(mode="json"),
    )
    return monitor


@router.post("/monitors/{rule_id}/unmute", response_model=MonitorDetailResponse)
async def unmute_monitor(
    session: SessionDep,
    slug: str,
    rule_id: uuid.UUID,
    _current_user: EditorUserDep,
    audit: AuditDep,
) -> MonitorDetailResponse:
    monitor = await alerting_monitors.unmute_monitor(session, slug, rule_id)
    await audit("alert_rule.unmute", target_id=monitor.rule_id, target_name=monitor.rule_name)
    return monitor


@router.get("/alert-inbox", response_model=AlertInboxListResponse)
async def list_alert_inbox(
    session: SessionDep,
    slug: str,
    # An enum, so a typo is a 422. Status is filtered in Python against the derived
    # group status, where an unknown value would match nothing and read as "no
    # incidents".
    status: AlertInboxStatus | None = None,
    # Bounds on `latest_delivery_at` — when the incident last spoke, which is
    # the column the card leads with and the one triage asks about. Both are
    # INCLUSIVE, and both are narrowings INSIDE the list's own window: nothing
    # here can reach an incident older than INBOX_LOOKBACK_DAYS, or one the
    # source cap dropped. The page states that; the API cannot, so it must not
    # be read as an unbounded date search.
    last_fired_from: datetime | None = None,
    last_fired_to: datetime | None = None,
    # Enums, not bare strings, for the reason `status` is one: a typo has to be
    # a 422 rather than an empty inbox nobody can explain.
    scope_type: MetricScopeType | None = None,
    direction: AnomalyDirection | None = None,
    # Case-insensitive substring over scope names and refs. Uses FreeTextFilter
    # for consistent NUL-byte handling across API filters (schemas/text_filters.py).
    scope: Annotated[FreeTextFilter | None, Query(max_length=200)] = None,
    offset: Offset = 0,
    limit: int = Query(50, ge=1, le=200),
    # Keyset continuation from a previous page's `next_cursor`.
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> AlertInboxListResponse:
    _reject_cursor_with_offset(cursor, offset)
    return await alerting_deliveries.list_alert_inbox(
        session,
        slug,
        status=status,
        filters=alerting_deliveries.InboxFilters(
            last_fired_from=last_fired_from,
            last_fired_to=last_fired_to,
            scope_type=scope_type,
            direction=direction,
            scope=scope,
        ),
        offset=offset,
        limit=limit,
        cursor=cursor,
    )


# ``audit_log.target_name`` is String(255), and a wide incident's joined scope
# list can exceed it.
_AUDIT_TARGET_NAME_MAX = 255


def incident_audit_name(
    group: AlertInboxGroupResponse | None, correlation_group_id: uuid.UUID
) -> str:
    """Build the audit ``target_name`` for an ``alert_inbox.*`` action.

    Uses ``scope_type`` and ``scope_names`` (matching the inbox card, capped at
    255 chars) while ``target_id`` keeps the group UUID. Falls back to the UUID
    when ``group`` is ``None`` (e.g. its deliveries were deleted mid-batch).
    """
    if group is None or not group.scope_names:
        return str(correlation_group_id)
    label = f"{group.scope_type} · {', '.join(group.scope_names)}"
    if len(label) <= _AUDIT_TARGET_NAME_MAX:
        return label
    return f"{label[: _AUDIT_TARGET_NAME_MAX - 1]}…"


# Must stay registered before ``/{correlation_group_id}`` routes: otherwise a
# matching method on ``/{correlation_group_id}`` swallows literal "bulk-actions"
# and rejects it with 422 as an invalid UUID.
@router.post("/alert-inbox/bulk-actions", response_model=AlertInboxBulkActionResponse)
async def apply_alert_inbox_bulk_action(
    session: SessionDep,
    slug: str,
    data: AlertInboxBulkActionRequest,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertInboxBulkActionResponse:
    """Apply one triage action atomically to a batch of alert inbox incidents.

    Requires editor access. Validates all incident IDs before updating any
    state so the batch either succeeds for all items or changes nothing.
    """
    result = await alerting_deliveries.apply_alert_inbox_bulk_action(
        session,
        slug,
        data,
        current_user.id,
    )
    # Write one audit row per incident with ``alert_inbox.{action}`` so bulk
    # actions are searchable by target_id like single actions, linked by
    # ``batch_id`` and ``batch_size``. Omit the full id list from each row to
    # avoid duplicating up to 200 ids per row.
    acted_group_ids = alerting_deliveries.dedupe_correlation_group_ids(data.correlation_group_ids)
    action_payload = data.model_dump(exclude={"correlation_group_ids"})
    # Matched by id, not by position: ``groups`` can be shorter than the batch.
    rebuilt_groups = {group.correlation_group_id: group for group in result.groups}
    for group_id in acted_group_ids:
        await audit(
            f"alert_inbox.{data.action}",
            target_type="alert_correlation_group",
            target_id=group_id,
            target_name=incident_audit_name(rebuilt_groups.get(group_id), group_id),
            payload={
                **action_payload,
                "batch_id": result.batch_id,
                "batch_size": len(acted_group_ids),
            },
            # Commit the incident changes and all audit rows together so an
            # audit failure rolls back the whole batch.
            commit=False,
        )
    await session.commit()
    await alerting_deliveries.invalidate_inbox_caches()
    return result


@router.get("/alert-inbox/{correlation_group_id}", response_model=AlertInboxGroupResponse)
async def get_alert_inbox_group(
    session: SessionDep,
    slug: str,
    correlation_group_id: uuid.UUID,
) -> AlertInboxGroupResponse:
    """Return one alert inbox incident by id, ignoring the list lookback window."""
    return await alerting_deliveries.get_alert_inbox_group(session, slug, correlation_group_id)


@router.post("/alert-inbox/{correlation_group_id}/actions", response_model=AlertInboxActionResponse)
async def apply_alert_inbox_action(
    session: SessionDep,
    slug: str,
    correlation_group_id: uuid.UUID,
    data: AlertInboxActionRequest,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> AlertInboxActionResponse:
    result = await alerting_deliveries.apply_alert_inbox_action(
        session,
        slug,
        correlation_group_id,
        data,
        current_user.id,
    )
    # ``audit`` commits the incident change and its audit row in one transaction.
    await audit(
        f"alert_inbox.{data.action}",
        target_type="alert_correlation_group",
        target_id=correlation_group_id,
        target_name=incident_audit_name(result.group, correlation_group_id),
        payload=data,
    )
    await alerting_deliveries.invalidate_inbox_caches()
    return result


@router.post(
    "/alert-inbox/{correlation_group_id}/notify-owners",
    response_model=NotifyOwnersResponse,
)
async def notify_alert_inbox_owners(
    session: SessionDep,
    slug: str,
    correlation_group_id: uuid.UUID,
    current_user: EditorUserDep,
    audit: AuditDep,
) -> NotifyOwnersResponse:
    """Email owners of this incident's event type or metric once.

    Requires editor access. Returns one entry per owner, at most 20, or an empty
    list when there are no owners. ``skipped`` and ``failed`` owners are entries,
    not errors. An owner already emailed this way about this incident in the last
    10 minutes is skipped.
    """
    result = await alert_owner_notify_service.notify_incident_owners(
        session, slug, correlation_group_id, current_user
    )
    await audit(
        "alert_inbox.notify_owners",
        target_type="alert_correlation_group",
        target_id=correlation_group_id,
        target_name=result.target_name,
        project=result.project,
        payload={
            "owners": [
                {"user_id": str(owner.user_id) if owner.user_id else None, "status": owner.status}
                for owner in result.response.owners
            ],
        },
    )
    return result.response
