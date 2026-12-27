"""What must hold right before an alert or a plain message leaves tripl.

Each guard raises a :class:`SendRefusedError` whose text the operator reads.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import object_session
from sqlalchemy.orm.attributes import set_committed_value

from tripl.core.id_chunks import chunked
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project


class SendRefusedError(ValueError):
    """tripl's own decision not to send. Never retried automatically.

    A type of its own because the message quotes operator-chosen names and the
    last send error, whose wording alone can read as a transient failure.
    """


def assert_egress_allowed(destination: AlertDestination, project: Project | None) -> None:
    """Refuse outbound sends from a demo project to any non-``demo_sink`` destination.

    Every sender must call this itself before its network request, even if its query
    excludes demo projects: a row can predate the API's own refusal. Delivery send
    tasks call it before rendering, so a refusal costs no AI call.
    """
    if (
        project is not None
        and project.is_demo
        and destination.type != AlertDestinationType.demo_sink
    ):
        raise SendRefusedError(
            "External alert delivery is disabled for demo projects: destination "
            f"{destination.name!r} ({destination.type}) is not a local demo sink. "
            "Nothing was sent."
        )


def assert_destination_enabled(destination: AlertDestination) -> None:
    """Refuse delivery when ``destination.enabled`` is False (pre-render gate).

    Raises :class:`SendRefusedError` (not auto-retried) so queued, reaped, and
    Inbox retries stop. Pair with :func:`assert_destination_still_enabled`
    before egress; ``alerting_test_send`` skips this to test disabled channels.
    """
    if not destination.enabled:
        raise SendRefusedError(
            f"Alert destination {destination.name!r} is disabled: alerts are not "
            "routed here. Nothing was sent."
        )


def assert_destination_still_enabled(destination: AlertDestination) -> None:
    """Re-read ``AlertDestination.enabled`` from the database right before egress.

    Worker sessions use ``expire_on_commit=False``, so re-checking the cached
    attribute would miss toggles flipped during slow rendering or AI calls.
    The read must not flush, so never use ``session.refresh`` here. The send task
    keeps mutating the ``delivery.payload_snapshot`` dict after this call. After a
    flush the ORM misses those changes, and keys such as ``external_issue_key`` are
    never saved. A deleted destination is refused. A detached one keeps its loaded value.
    """
    session = object_session(destination)
    if session is not None:
        with session.no_autoflush:
            still_enabled = session.execute(
                select(AlertDestination.enabled).where(AlertDestination.id == destination.id)
            ).scalar_one_or_none()
        if still_enabled is None:
            raise SendRefusedError(
                f"Alert destination {destination.name!r} no longer exists; nothing was sent."
            )
        set_committed_value(destination, "enabled", still_enabled)
    assert_destination_enabled(destination)


def assert_rule_active(rule: AlertRule, *, now: datetime | None = None) -> None:
    """Refuse queued alerts after an operator disables or mutes their monitor."""
    if not rule.enabled:
        raise SendRefusedError(f"Alert rule {rule.name!r} is disabled; nothing was sent.")
    muted_until = rule.muted_until
    if muted_until is not None and muted_until > (now or datetime.now(UTC)):
        raise SendRefusedError(f"Alert rule {rule.name!r} is muted; nothing was sent.")


def assert_rule_still_active(rule: AlertRule) -> None:
    """Read the rule switches immediately before outbound delivery."""
    session = object_session(rule)
    if session is not None:
        with session.no_autoflush:
            state = session.execute(
                select(AlertRule.enabled, AlertRule.muted_until).where(AlertRule.id == rule.id)
            ).one_or_none()
        if state is None:
            raise SendRefusedError(f"Alert rule {rule.name!r} no longer exists; nothing was sent.")
        set_committed_value(rule, "enabled", state.enabled)
        set_committed_value(rule, "muted_until", state.muted_until)
    assert_rule_active(rule)


#: Inbox statuses that mean "do not send this incident".
SILENCING_INBOX_STATUSES = ("acknowledged", "resolved", "false_positive", "muted")


def assert_retry_still_wanted(delivery: AlertDelivery) -> None:
    """Refuse an automatic retry the reader no longer needs.

    Refused when newer deliveries to this destination carry every incident, or when all
    are silenced in the Inbox. A mix still sends, and so does an item with no incident.
    First sends and the Inbox Retry (``dispatch_attempts == 0``) are never refused here.
    """
    session = object_session(delivery)
    if delivery.dispatch_attempts == 0 or session is None:
        return
    # No autoflush, for the reason assert_destination_still_enabled gives.
    with session.no_autoflush:
        groups = set(
            session.scalars(
                select(AlertDeliveryItem.correlation_group_id).where(
                    AlertDeliveryItem.delivery_id == delivery.id
                )
            )
        )
        if not groups or None in groups:
            return
        resent: set[uuid.UUID | None] = set()
        silenced: set[uuid.UUID] = set()
        for chunk in chunked(list(groups)):
            resent.update(
                session.scalars(
                    select(AlertDeliveryItem.correlation_group_id)
                    .join(AlertDelivery, AlertDeliveryItem.delivery_id == AlertDelivery.id)
                    .where(
                        AlertDeliveryItem.correlation_group_id.in_(chunk),
                        AlertDelivery.destination_id == delivery.destination_id,
                        AlertDelivery.created_at > delivery.created_at,
                    )
                )
            )
            silenced.update(
                session.scalars(
                    select(AlertCorrelationState.correlation_group_id).where(
                        AlertCorrelationState.project_id == delivery.project_id,
                        AlertCorrelationState.correlation_group_id.in_(chunk),
                        AlertCorrelationState.status.in_(SILENCING_INBOX_STATUSES),
                        # A lapsed timed mute no longer silences anything.
                        or_(
                            AlertCorrelationState.status != "muted",
                            AlertCorrelationState.muted_until.is_(None),
                            AlertCorrelationState.muted_until > datetime.now(UTC),
                        ),
                    )
                )
            )
    if resent == groups:
        reason = "a newer delivery to this destination carries the same incident"
    elif silenced == groups:
        reason = "the incident was silenced in the Inbox"
    else:
        return
    last_error = f" Last error: {delivery.error_message}" if delivery.error_message else ""
    raise SendRefusedError(f"Not retried: {reason}.{last_error}")
