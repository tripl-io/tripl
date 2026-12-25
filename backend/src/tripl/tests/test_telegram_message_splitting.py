"""A Telegram delivery over the message limit: split, resumed after a part failed, never resent."""

import uuid

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.tests._alert_world import _retry_from_inbox, _seed_telegram_length_case, _telegram_units
from tripl.worker.tasks import alerts as alerts_task


def _times_item_delivered(delivered: str, scope_name: str) -> int:
    """How many times an item reached the chat.

    The default item names its scope twice (the sentence, then the numbers
    line), so it is counted by the numbers line, which every item has once.
    """
    return delivered.count(f"Event {scope_name}:")


def test_send_alert_delivery_splits_a_long_telegram_delivery_across_messages(
    sync_session_factory,
    monkeypatch,
) -> None:
    """Every matched item reaches the reader, across as many messages as it takes.

    That is what alerting.md promises. The renderer used to stop at the first
    item that would not fit and append "+N more of 14 not shown (message length
    limit)" — while the success path stamps ``last_notified_at`` on EVERY item
    of the delivery, so the cut scopes were recorded as told and stayed silent
    until they stopped firing and re-opened.
    """
    sent_payloads: list[dict[str, object]] = []

    delivery_id, scope_names = _seed_telegram_length_case(
        sync_session_factory,
        item_count=14,
        message_template="[tripl] ${matched_count} alerts\n${items_text}",
    )

    def telegram_post_json(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> None:
        sent_payloads.append(body)
        # Telegram's own rule, in Telegram's own units and wording.
        if _telegram_units(str(body["text"])) > 4096:
            raise ValueError(
                "HTTP 400 from https://api.telegram.org/bot***/sendMessage: "
                "Bad Request: message is too long"
            )

    monkeypatch.setattr("tripl.outbound.http.post_json", telegram_post_json)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    bodies = [str(payload["text"]) for payload in sent_payloads]
    delivered = "\n".join(bodies)
    missing = [name for name in scope_names if name not in delivered]
    assert missing == [], (
        f"{len(missing)} of {len(scope_names)} matched items never reached Telegram "
        f"across {len(bodies)} message(s): {missing}"
    )
    # Split, not repeated: an item belongs to exactly one message.
    assert [_times_item_delivered(delivered, name) for name in scope_names] == [1] * len(
        scope_names
    )
    assert [_telegram_units(body) for body in bodies if _telegram_units(body) > 4096] == []
    assert len(bodies) > 1
    assert "not shown" not in delivered
    assert result["status"] == "sent"

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
        assert persisted.payload_snapshot is not None
        assert persisted.payload_snapshot["telegram_message_parts"] == len(bodies)


def test_send_alert_delivery_never_re_renders_telegram_at_a_bigger_budget(
    sync_session_factory,
    monkeypatch,
) -> None:
    """A too-long message must not be answered with an equally long one.

    The retry this replaces recomputed the item budget from whether an AI note
    was actually produced, while the render that had just been refused reserved
    room for one because the RULE has notes enabled. A rule whose note came back
    empty therefore retried at 3696 characters after failing at 2496 — a budget
    that fits MORE items, so the second body was longer than the first and was
    refused identically, and the delivery failed. The long custom preamble here
    is what pushes the first render over the ceiling in the first place.
    """
    sent_payloads: list[dict[str, object]] = []

    preamble = "\n".join(
        f"Runbook step {step}: check the release dashboard, then the deploy log, "
        "then page the on-call engineer if the drop holds for two buckets."
        for step in range(15)
    )
    delivery_id, scope_names = _seed_telegram_length_case(
        sync_session_factory,
        item_count=12,
        message_template=f"[tripl] ${{matched_count}} alerts\n{preamble}\n${{items_text}}",
        ai_explanation_enabled=True,
    )

    def telegram_post_json(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> None:
        sent_payloads.append(body)
        if _telegram_units(str(body["text"])) > 4096:
            raise ValueError(
                "HTTP 400 from https://api.telegram.org/bot***/sendMessage: "
                "Bad Request: message is too long"
            )

    monkeypatch.setattr("tripl.outbound.http.post_json", telegram_post_json)
    # AI is enabled on the rule but the provider returns nothing — the exact
    # asymmetry the old retry arithmetic keyed on.
    monkeypatch.setattr(alerts_task, "_build_ai_explanation", lambda *args, **kwargs: None)

    result = alerts_task.send_alert_delivery.run(delivery_id)

    lengths = [_telegram_units(str(payload["text"])) for payload in sent_payloads]
    refused = [length for length in lengths if length > 4096]
    assert refused == [], (
        f"{len(refused)} of {len(lengths)} attempts were over Telegram's 4096-unit "
        f"ceiling; the attempts measured {lengths}"
    )
    delivered = "\n".join(str(payload["text"]) for payload in sent_payloads)
    missing = [name for name in scope_names if name not in delivered]
    assert missing == [], (
        f"{len(missing)} of {len(scope_names)} matched items never reached Telegram: {missing}"
    )
    assert result["status"] == "sent"

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value


def test_send_alert_delivery_resumes_a_partly_sent_telegram_split(
    sync_session_factory,
    monkeypatch,
) -> None:
    """A retry must not re-send the messages that already reached the reader.

    A long delivery goes out as several Telegram messages posted back to back.
    If the chat's rate limit answers 429 (or the connection times out, or the
    API 5xxes) on the second one, the first is already with the reader, but the
    delivery is recorded failed — and the retry, manual from the Inbox or from
    the stale-pending reaper, used to re-render and re-send EVERY message.
    """
    accepted: list[str] = []
    attempts: list[list[str]] = []
    fail_after_first = True

    delivery_id, scope_names = _seed_telegram_length_case(
        sync_session_factory,
        item_count=14,
        message_template="[tripl] ${matched_count} alerts\n${items_text}",
    )

    def telegram_post_json(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> None:
        text = str(body["text"])
        attempts[-1].append(text)
        if fail_after_first and len(attempts[-1]) > 1:
            # Neither a MarkdownV2 parse error nor an over-4096 rejection: the
            # ordinary transport failure that used to propagate untracked.
            raise ValueError(
                "HTTP 429 from https://api.telegram.org/bot***/sendMessage: "
                "Too Many Requests: retry after 27"
            )
        accepted.append(text)

    monkeypatch.setattr("tripl.outbound.http.post_json", telegram_post_json)

    attempts.append([])
    first = alerts_task.send_alert_delivery.run(delivery_id)
    assert first["status"] == "failed"
    assert len(attempts[0]) > 1, (
        "the delivery did not split into several messages, so this test is not "
        f"exercising a partial send: {[len(body) for body in attempts[0]]}"
    )
    first_message_names = [name for name in scope_names if name in accepted[0]]
    assert first_message_names, "the first message carried no items"

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.failed.value

    fail_after_first = False
    _retry_from_inbox(sync_session_factory, delivery_id)
    attempts.append([])
    second = alerts_task.send_alert_delivery.run(delivery_id)
    assert second["status"] == "sent"

    resent = [name for name in first_message_names if any(name in body for body in attempts[1])]
    assert resent == [], (
        f"the retry re-sent {len(resent)} of {len(first_message_names)} items the reader "
        f"had already received in the first message: {resent}"
    )
    delivered = "\n".join(accepted)
    assert [_times_item_delivered(delivered, name) for name in scope_names] == [1] * len(
        scope_names
    ), (
        "every matched item must reach the reader exactly once across the failed "
        f"attempt and the retry; counts were "
        f"{ {name: _times_item_delivered(delivered, name) for name in scope_names} }"
    )


def test_send_alert_delivery_retry_of_a_fully_sent_telegram_split_sends_nothing(
    sync_session_factory,
    monkeypatch,
) -> None:
    """Retry after every part landed completes the record, it does not re-send.

    The send loop can finish and the delivery still be recorded failed — the
    worker is SIGKILLed before the status commit and ``task_acks_late`` re-runs
    the task, or the bookkeeping after the loop raises. Retry then has nothing
    left to tell the reader, so it only finishes the row.
    """
    attempts: list[list[str]] = []
    fail_after_all = True

    delivery_id, scope_names = _seed_telegram_length_case(
        sync_session_factory,
        item_count=14,
        message_template="[tripl] ${matched_count} alerts\n${items_text}",
    )

    def telegram_post_json(
        url: str,
        body: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> None:
        attempts[-1].append(str(body["text"]))

    monkeypatch.setattr("tripl.outbound.http.post_json", telegram_post_json)

    def stamp_rule_state(*args: object, **kwargs: object) -> None:
        # Stands in for a worker death between the last accepted message and
        # the status=sent commit: everything is out, nothing is recorded sent.
        if fail_after_all:
            raise RuntimeError("worker died before the status commit")

    monkeypatch.setattr(alerts_task, "_stamp_rule_state", stamp_rule_state)

    attempts.append([])
    first = alerts_task.send_alert_delivery.run(delivery_id)
    assert first["status"] == "failed"
    assert len(attempts[0]) > 1

    fail_after_all = False
    _retry_from_inbox(sync_session_factory, delivery_id)
    attempts.append([])
    second = alerts_task.send_alert_delivery.run(delivery_id)

    assert attempts[1] == [], (
        f"the retry re-sent {len(attempts[1])} message(s) the reader already had"
    )
    assert second["status"] == "sent"
    delivered = "\n".join(attempts[0])
    assert [_times_item_delivered(delivered, name) for name in scope_names] == [1] * len(
        scope_names
    )

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        assert persisted.status == AlertDeliveryStatus.sent.value
