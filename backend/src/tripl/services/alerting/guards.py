"""What must hold right before an alert or a plain message leaves tripl.

Each guard raises a ``ValueError`` whose text the operator reads.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import object_session
from sqlalchemy.orm.attributes import set_committed_value

from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project


def assert_egress_allowed(destination: AlertDestination, project: Project | None) -> None:
    """Refuse an outbound send from a demo project.

    A demo project is strictly zero-egress: the only sendable destination it may
    have is the local ``demo_sink``. The API refuses to create or enable an
    external destination on one, so what this guard covers is a row that exists
    anyway — written before that API guard, or by hand against the database.

    Every path that MINTS a delivery (scan dispatch, manual retry, stale-pending
    re-dispatch, the flushed digest) funnels through a send task, which is why
    the guard that actually stops the send lives here. "The flushed digest"
    means ``alert_digest_send.send_alert_digest``, which mints deliveries and
    calls this; it is NOT the weekly plan digest, which the older wording "the
    scheduled digest" read as.

    Two worker senders mint nothing and resolve a destination themselves: the
    weekly plan digest and the sunset alert. They are not outside the guard —
    ``alerts_digest._send_digest_to_destination`` calls it directly — but there
    it is a backstop, because both tasks already exclude demo projects in their
    SELECT. The one destination send genuinely outside it is the
    **Test** button, which calls this predicate from
    ``services/_alerting_test_send.send_destination_test``.

    The send tasks run it BEFORE rendering, so a refusal costs no AI round-trip;
    the digest sender runs it after building its message and says why there.
    """
    if (
        project is not None
        and project.is_demo
        and destination.type != AlertDestinationType.demo_sink
    ):
        raise ValueError(
            "External alert delivery is disabled for demo projects: destination "
            f"{destination.name!r} ({destination.type}) is not a local demo sink. "
            "Nothing was sent."
        )


def assert_destination_enabled(destination: AlertDestination) -> None:
    """Refuse a send through a destination the operator switched off.

    Every path that MINTS a delivery already filters on ``enabled`` — the
    dispatcher's ``_load_enabled_alert_destinations``, both of the flusher's
    destination selects — so a row exists at all only because the toggle was on
    when the signal fired. What none of them can cover is the interval between
    minting and sending, and that interval is not the millisecond it sounds
    like: a ``.delay()`` that failed, the stranded-delivery
    reaper's fifteen-minute redispatch, and the Inbox Retry button each hand an
    OLD row to a send task, and the toggle can have moved since. So the check
    belongs beside :func:`assert_egress_allowed`, for the same reason that one
    does — the send task is the chokepoint every dispatcher funnels through —
    and it reads the toggle at the moment of SENDING rather than the moment of
    deciding, which is what "route no alerts here"
    (website/docs/use/alerting.md) has to mean to be worth anything.

    Called where the send tasks call it — at the top, before the render — this
    is the CHEAP half of that and NOT yet the moment of sending: the render in
    between is an AI round-trip and a set of sparkline/top-mover warehouse
    reads, which on a 24-item digest is where the seconds are. The moment of
    sending is :func:`assert_destination_still_enabled` below, which both send
    tasks run again immediately before their outbound call and which
    ``alerts_digest._send_digest_to_destination`` — having no render of its own
    to protect — runs instead of this one.

    It raises rather than returning quietly so the Inbox carries a failed
    delivery naming the cause, instead of an alert that simply never arrived.
    Nothing resurrects that row behind the operator's back either: the reaper's
    failed arm excludes disabled destinations by design, and a hand-pressed
    Retry meets this same guard while the toggle is still off.

    The **Test** button is deliberately NOT subject to this. It is a separate
    endpoint that writes no delivery, and checking credentials before switching
    a destination back on is the commonest reason to press it
    (``services/_alerting_test_send.py``); disabled stops alerts, not answers.
    """
    if not destination.enabled:
        raise ValueError(
            f"Alert destination {destination.name!r} is disabled: alerts are not "
            "routed here. Nothing was sent."
        )


def assert_destination_still_enabled(destination: AlertDestination) -> None:
    """:func:`assert_destination_enabled`, re-READ, for the line before an egress.

    The check above is placed where a refusal is cheapest; this one is placed
    where a refusal is TRUE. Between them sits everything the send task does
    before it touches the network — the AI round-trip, the sparkline and
    top-mover warehouse reads, the template render, and in the digest sender an
    entire batch of other members rendered and committed. That is the window an
    operator actually flips a toggle in: the alert storm they are switching the
    channel off because of is the same storm that made the render slow.

    Re-READ rather than re-checked, and that is the whole of this function.
    Worker sessions are built ``expire_on_commit=False`` (worker/db.py) and
    nothing between the two calls expires the row, so calling
    :func:`assert_destination_enabled` a second time on the same instance
    would hand back the value the first call already saw and could never
    disagree with it — a guard that cannot fail. So this reads the column
    itself: one primary-key SELECT of one column per delivery (or per digest
    group), not one per item, and not a second load of the destination's
    secrets.

    NOT ``session.refresh``, and not an ordinary ``session.execute`` either.
    Both FLUSH first, and a flush in the middle of the send is not harmless
    here: it freezes ``delivery.payload_snapshot``'s committed state on the very
    dict the branches below go on to mutate in place, after which re-assigning
    that same object is no longer a change the unit of work can see — and
    ``delivery_mode`` for a demo sink, or ``external_issue_key`` for a ticket,
    never reaches the row. Hence ``no_autoflush`` around the read, and
    ``set_committed_value`` to land the answer on the instance without marking
    it dirty (the idiom ``services/_branch_counterparts.py`` uses for the same
    reason: a read that must not become a write).

    A destination with no session — one a caller built or detached itself —
    keeps the value it was loaded with rather than raising, because the only
    honest answer available is the one already in hand.

    A destination DELETED mid-flight reads back as no row at all. That is
    refused too, by the same ``ValueError`` and into the same ``failed`` row: a
    delivery pointing at a destination that no longer exists is not one to send
    to either, and saying so in the error the operator reads beats an
    ``ObjectDeletedError`` from the ORM.
    """
    session = object_session(destination)
    if session is not None:
        with session.no_autoflush:
            still_enabled = session.execute(
                select(AlertDestination.enabled).where(AlertDestination.id == destination.id)
            ).scalar_one_or_none()
        if still_enabled is None:
            raise ValueError(
                f"Alert destination {destination.name!r} no longer exists; nothing was sent."
            )
        set_committed_value(destination, "enabled", still_enabled)
    assert_destination_enabled(destination)


def assert_rule_active(rule: AlertRule, *, now: datetime | None = None) -> None:
    """Refuse queued alerts after an operator disables or mutes their monitor."""
    if not rule.enabled:
        raise ValueError(f"Alert rule {rule.name!r} is disabled; nothing was sent.")
    muted_until = rule.muted_until
    if muted_until is not None and muted_until > (now or datetime.now(UTC)):
        raise ValueError(f"Alert rule {rule.name!r} is muted; nothing was sent.")


def assert_rule_still_active(rule: AlertRule) -> None:
    """Read the rule switches immediately before outbound delivery."""
    session = object_session(rule)
    if session is not None:
        with session.no_autoflush:
            state = session.execute(
                select(AlertRule.enabled, AlertRule.muted_until).where(AlertRule.id == rule.id)
            ).one_or_none()
        if state is None:
            raise ValueError(f"Alert rule {rule.name!r} no longer exists; nothing was sent.")
        set_committed_value(rule, "enabled", state.enabled)
        set_committed_value(rule, "muted_until", state.muted_until)
    assert_rule_active(rule)
