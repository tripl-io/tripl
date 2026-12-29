"""What a resumed Telegram digest says about itself.

Once the remainder needs more than one message:

* every part of the retry summarises the whole digest, not the leftovers;
* the parts continue the reader's numbering instead of restarting at one;
* a lone remaining message still says it is the last;
* the continued marker is reserved for, so it cannot overflow the ceiling;
* the send task hands the splitter both facts, and the part count it reads
  them from advances once per accepted message.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from html import unescape

from sqlalchemy.orm import Session, sessionmaker

from tripl.alert_templates import (
    ALERT_MESSAGE_FORMAT_PLAIN,
    ALERT_MESSAGE_FORMAT_TELEGRAM_HTML,
    DIGEST_ALERT_MESSAGE_TEMPLATES,
    render_footer_line,
)
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.tests._alert_world import _seed_telegram_length_case
from tripl.tests._render_requests import render_request
from tripl.worker.tasks import alerts_messages as am
from tripl.worker.tasks.alerts import (
    TELEGRAM_DELIVERED_ITEM_IDS_KEY,
    TELEGRAM_PARTS_DELIVERED_KEY,
    _read_delivered_part_count,
    _record_delivered_items,
    send_alert_delivery,
)

_TG = ALERT_MESSAGE_FORMAT_TELEGRAM_HTML

# The production item shape: the long URL rides inside a link label, which
# Telegram counts as free, so items stay compact and the ceilings below stay
# small enough for a reader of this file to hold in their head.
_ITEM_URL = (
    "https://tripl.example.com/p/acme-ios/alerting/"
    "c33ed139-da4d-429f-8ee9-f9c61e67d02c?item=event:12e1e41c&incident=514450c0"
)

# Buckets an hour apart, so the WHOLE digest's window is strictly wider than
# any tail of it. A header summarised over the remainder gets this wrong in a
# way that is visible without counting anything.
_FIRST_BUCKET_HOUR = 8

# 08:00–19:00 UTC over twelve items, which is 11:00–22:00 in Moscow. Written
# out rather than derived because it is the string the reader sees; the
# remainder-scoped window this issue is about starts later on the same day.
_WHOLE_WINDOW = "Sep 06, 11:00–22:00 Europe/Moscow"


def _digest_delivery(count: int):
    """A Telegram digest delivery held in memory, in the layout the product ships."""
    items = [
        AlertDeliveryItem(
            id=uuid.uuid4(),
            delivery_id=uuid.uuid4(),
            scope_type="event",
            scope_ref=str(uuid.uuid4()),
            scope_name=f"main:tap:snippet:{index:03d}",
            bucket=datetime(2026, 9, 6, _FIRST_BUCKET_HOUR + index, tzinfo=UTC),
            direction="drop",
            actual_count=15403,
            expected_count=32048,
            absolute_delta=16645,
            percent_delta=51.9,
            details_path=_ITEM_URL,
            monitoring_path=None,
        )
        for index in range(count)
    ]
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        type=AlertDestinationType.telegram,
        name="All",
    )
    rule = AlertRule(id=uuid.uuid4(), destination_id=destination.id, name="TG", message_format=_TG)
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=destination.project_id,
        scan_config_id=uuid.uuid4(),
        destination_id=destination.id,
        rule_id=rule.id,
        channel=AlertDestinationType.telegram,
        matched_count=len(items),
    )
    delivery.items = items
    project = Project(id=delivery.project_id, name="acme-ios", slug="acme-ios", description="")
    return delivery, destination, rule, project, items


def _render_remainder(delivery, destination, rule, project, remainder):
    """The unsplit render ``send_alert_delivery`` performs before it splits."""
    return am._render_delivery_message(
        render_request(
            delivery,
            destination=destination,
            rule=rule,
            scan_name="Snowplow Events (iOS)",
            project=project,
            digest=True,
            project_timezone="Europe/Moscow",
        ),
        _TG,
        items=remainder,
    )


def _resume_parts(
    delivery,
    destination,
    rule,
    project,
    remainder,
    *,
    part_offset,
    max_chars,
):
    """Split that render exactly as the send task's Telegram arm does."""
    message = _render_remainder(delivery, destination, rule, project, remainder)
    return am.split_telegram_messages(
        render_request(
            delivery,
            destination=destination,
            rule=rule,
            scan_name="Snowplow Events (iOS)",
            project=project,
            digest=True,
            project_timezone="Europe/Moscow",
        ),
        _TG,
        message=message,
        items=remainder,
        part_offset=part_offset,
        max_chars=max_chars,
    )


def _visible(text: str) -> str:
    """What Telegram shows once it has parsed the entities away."""
    return unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text))


def _headlines(parts) -> list[str]:
    return [_visible(text).splitlines()[0] for text, _items in parts]


def _wrapper_width(project: Project) -> int:
    """What the default digest wrapper adds to EVERY part: " · <project>" and the footer.

    The ceilings below were measured before the wrapper existed. It adds the
    same width to every part, so a ceiling shifted by it packs exactly as the
    measured one did, and the sweeps' findings carry over unchanged.
    """
    footer = am.telegram_visible_length(render_footer_line("telegram", _TG), _TG)
    return footer + len(f" · {project.name}")


def _window_lines(parts) -> list[str]:
    return [_visible(text).splitlines()[1] for text, _items in parts]


def _markers(parts) -> list[str]:
    return [line.rsplit(am._WINDOW_LABEL_SEPARATOR, 1)[-1] for line in _window_lines(parts)]


def test_every_part_of_a_resumed_digest_summarises_the_whole_digest() -> None:
    """A retry that needs two messages must not summarise the leftovers twice.

    ``split_telegram_messages`` renders every part it packs from the remainder,
    and the header must still describe the delivery: otherwise the reader holds
    "1/3" and "2/3" saying "12 alerts" over an 11:00 window, then two more
    messages saying "8 alerts" over a 15:00 one.

    The body assertion holds either way, deliberately: a "fix" that summarised
    the whole digest by re-listing it would be no fix, and this is where that
    would show.
    """
    delivery, destination, rule, project, items = _digest_delivery(12)
    remainder = items[4:]

    parts = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=2,
        max_chars=400 + _wrapper_width(project),
    )

    # Fixture guard, not the contract: with one part the header comes from the
    # caller's own render and this proves nothing about the splitter.
    assert len(parts) > 1, "the remainder must need more than one message"
    assert all("12 alerts" in headline for headline in _headlines(parts)), _headlines(parts)
    assert not any("8 alerts" in headline for headline in _headlines(parts)), _headlines(parts)
    assert all(line.startswith(_WHOLE_WINDOW) for line in _window_lines(parts)), _window_lines(
        parts
    )
    # ...while each part still lists only its own share, and between them the
    # remainder exactly once.
    carried = [item.scope_name for _text, part_items in parts for item in part_items]
    assert carried == [item.scope_name for item in remainder]


def test_a_resumed_digest_numbers_its_parts_after_the_ones_already_sent() -> None:
    """Restarting at "1/2" reads as a second digest, not the rest of one.

    The reader already has two messages of this delivery, numbered 1/3 and 2/3
    by the attempt that failed. The retry's two messages are the third and
    fourth they will hold.

    The line under test is ``part_label=f"{part_offset + index + 1}/{part_offset
    + len(parts)}"``. Drop either ``part_offset`` term and the markers come back
    as ``["1/2", "2/2"]`` — which is what the control below asserts a FIRST
    attempt still produces, so the offset cannot be faked by numbering every
    digest from somewhere else.
    """
    delivery, destination, rule, project, items = _digest_delivery(12)
    remainder = items[4:]

    resumed = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=2,
        max_chars=400 + _wrapper_width(project),
    )
    first_attempt = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=0,
        max_chars=400 + _wrapper_width(project),
    )

    assert _markers(resumed) == ["3/4", "4/4"]
    assert _markers(first_attempt) == ["1/2", "2/2"]


def test_the_last_remaining_message_of_a_resumed_digest_says_it_is_the_last() -> None:
    """One message is still SOME message once earlier ones exist.

    The no-split shortcut returns the caller's already-rendered text untouched,
    and that text carries no marker — so before this change the final message of
    a recovered digest arrived unnumbered under a "1/3" and a "2/3", leaving the
    reader with no way to know the digest had finished. A first attempt that
    fits in one message must still carry nothing, which is the control: "1/1" is
    noise on the overwhelming majority of digests.

    Two separate returns hand back a lone part, and each gets its own case,
    because reverting either one alone must redden something. Restore the
    unconditional ``return [(message, list(delivery_items))]`` and the first
    marker assertion fails. Restore ``if not digest or len(parts) == 1`` and
    only the LAST case fails — the shortcut is what the first two go through,
    so they stay green and prove nothing about the packer's return.

    Reaching that packer with one part takes the one ceiling where the shortcut
    declines: high enough for the text, too low once the marker is on it. The
    result is over the ceiling and Telegram will refuse it, which is the
    documented fate of any single item that cannot be split — the marker does
    not cause that and must not be dropped to disguise it.
    """
    delivery, destination, rule, project, items = _digest_delivery(12)
    remainder = items[11:]

    resumed = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=2,
        max_chars=4096,
    )
    first_attempt = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=0,
        max_chars=4096,
    )

    assert len(resumed) == 1
    assert _markers(resumed) == ["3/3"]
    # The whole digest is still what it describes, unsplit or not.
    assert "12 alerts" in _headlines(resumed)[0]
    assert len(first_attempt) == 1
    assert _window_lines(first_attempt) == [_WHOLE_WINDOW], "a lone first part must carry no marker"

    # The same single item at the one ceiling the shortcut declines, so the
    # packer returns the lone part instead.
    message = _render_remainder(delivery, destination, rule, project, remainder)
    marker_cost = len(am._WINDOW_LABEL_SEPARATOR) + len("3/3")
    packed = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=2,
        max_chars=am.telegram_visible_length(message, _TG) + marker_cost - 1,
    )
    assert len(packed) == 1, "one item cannot be split, so this is the packer's lone-part return"
    assert _markers(packed) == ["3/3"]


def test_the_continued_marker_never_pushes_a_part_over_the_ceiling() -> None:
    """The reserve has to grow with the offset, or the marker overflows.

    The packer measures each part against a budget short by the widest marker
    it could stamp, because the marker is only stamped once packing has
    finished. ``part_offset`` widens that marker — eight items numbered from 97
    are stamped "98/99" where the item count alone reserved for "8/8" — so an
    offset added without widening the reserve re-opens exactly the hazard
    test_alert_digest_rendering.py's ``test_the_part_marker_never_pushes_a_part
    _over_the_ceiling`` closes for first attempts.

    296 (plus ``_wrapper_width``) rather than a round number, and offset 97
    rather than the 2 the cases above use, for the reason that test picks its
    own ceiling. The deficit here is two units, so it can only overflow a part
    that packing left within two units of the ceiling. Sweeping ceilings 290-349
    at offsets 2, 9, 97 and 998 without the widened reserve, exactly 296, 297,
    342 and 343 overflow and only at offsets of 9 and up — at offsets 2 and 4
    the marker never grows past "8/8" and there is no deficit to find. A sweep
    at a small offset, or in steps of ten, is green against the broken code and
    pins nothing; this one was, before it was measured.

    Revert ``widest_part = part_offset + len(delivery_items)`` to
    ``len(delivery_items)`` and the pinned assertion fails by those two units.
    """
    delivery, destination, rule, project, items = _digest_delivery(12)
    lone = items[8:]
    message = _render_remainder(delivery, destination, rule, project, lone)
    base = am.telegram_visible_length(message, _TG)
    marker_cost = len(am._WINDOW_LABEL_SEPARATOR) + len("3/3")

    fits = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        lone,
        part_offset=2,
        max_chars=base + marker_cost,
    )
    assert _markers(fits) == ["3/3"]
    assert am.telegram_visible_length(fits[0][0], _TG) <= base + marker_cost

    # One unit short: the marker no longer fits, so it splits rather than
    # sending something Telegram would refuse.
    splits = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        lone,
        part_offset=2,
        max_chars=base + marker_cost - 1,
    )
    assert len(splits) > 1
    for text, _part_items in splits:
        assert am.telegram_visible_length(text, _TG) <= base + marker_cost - 1

    remainder = items[4:]
    wrapper = _wrapper_width(project)
    pinned = _resume_parts(
        delivery,
        destination,
        rule,
        project,
        remainder,
        part_offset=97,
        max_chars=296 + wrapper,
    )
    assert len(pinned) > 1, "a single part would never have been measured against the budget"
    for text, _part_items in pinned:
        assert am.telegram_visible_length(text, _TG) <= 296 + wrapper, _markers(pinned)

    # Every ceiling in the band, because which ones sit within the deficit of a
    # part boundary is a property of the rendered text, not something to guess.
    for part_offset in (2, 9, 97, 998):
        for max_chars in range(290 + wrapper, 350 + wrapper):
            parts = _resume_parts(
                delivery,
                destination,
                rule,
                project,
                remainder,
                part_offset=part_offset,
                max_chars=max_chars,
            )
            for text, _part_items in parts:
                assert am.telegram_visible_length(text, _TG) <= max_chars, (
                    part_offset,
                    max_chars,
                )


def test_the_send_task_tells_the_splitter_the_whole_digest_and_where_to_resume(
    sync_session_factory,
    monkeypatch,
) -> None:
    """The two facts only ``send_alert_delivery`` can supply, pinned at the call site.

    The cases above prove the splitter USES them; nothing there would notice the
    send task quietly passing neither. Rather than build a remainder big enough
    to need two real messages, the splitter is replaced by a recorder — what is
    under test is the arguments, and the packing is somebody else's test.

    Delete ``part_offset=already_delivered_parts`` from the split call and the
    offset assertion fails. ``telegram_message_parts`` is seeded to a DIFFERENT
    number on purpose: it is the nearest-looking key, it is what the filed issue
    proposed reading, and reading it would make the offset 3.

    The final assertion is the other end of the same wire — the count the next
    resume would read has advanced by the one message this attempt got
    accepted. Drop the ``TELEGRAM_PARTS_DELIVERED_KEY`` line from
    ``_record_delivered_items`` and it stays at 2.
    """

    delivery_id, scope_names = _seed_telegram_length_case(
        sync_session_factory,
        item_count=12,
        # The product's own digest layout, not a lookalike.
        message_template=DIGEST_ALERT_MESSAGE_TEMPLATES[ALERT_MESSAGE_FORMAT_PLAIN],
    )
    with sync_session_factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None
        items = sorted(delivery.items, key=lambda item: item.scope_name)
        delivery.payload_snapshot = {
            "digest": True,
            TELEGRAM_DELIVERED_ITEM_IDS_KEY: sorted(str(item.id) for item in items[:8]),
            TELEGRAM_PARTS_DELIVERED_KEY: 2,
            "telegram_message_parts": 3,
        }
        session.commit()
        pending_names = {item.scope_name for item in items[8:]}

    calls: list[dict] = []

    def recording_split(request, _message_format, **kwargs):
        calls.append({"request": request, **kwargs})
        return [("resumed body", list(kwargs["items"]))]

    monkeypatch.setattr(
        "tripl.worker.tasks.alerts.split_telegram_messages",
        recording_split,
    )
    monkeypatch.setattr(
        "tripl.outbound.http.post_json",
        lambda url, body, headers=None: None,
    )

    result = send_alert_delivery.run(delivery_id)

    assert result["status"] == "sent"
    assert len(calls) == 1
    kwargs = calls[0]
    # It packs the remainder...
    assert {item.scope_name for item in kwargs["items"]} == pending_names
    # ...of a digest whose header describes the whole delivery.
    assert kwargs["request"].digest
    assert len(kwargs["request"].delivery.items) == len(scope_names)
    # ...and where the reader's numbering had got to.
    assert kwargs["part_offset"] == 2

    with sync_session_factory() as session:
        persisted = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert persisted is not None
        snapshot = persisted.payload_snapshot
        assert isinstance(snapshot, dict)
        assert snapshot[TELEGRAM_PARTS_DELIVERED_KEY] == 3
        assert snapshot["telegram_message_parts"] == 3, "the plan must not be overwritten by it"


def test_the_part_count_advances_once_per_accepted_message(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """One call, one accepted message, one increment — whatever it carried.

    The marker counts MESSAGES and the resume point counts ITEMS, and the two
    parts here carry different numbers of items so a count taken off
    ``delivered_ids`` would read 4 rather than 2.

    The reader's guards are pinned beside it because each is a real snapshot a
    hand-edit or an older row can produce, and the wrong answer is a mislabelled
    message rather than a crash: ``telegram_message_parts`` is the plan and not
    this, ``True`` is an ``int`` subclass that would pass a naive check, and a
    negative would number a message backwards.
    """
    delivery_id, _ = _seed_telegram_length_case(
        sync_session_factory, item_count=0, message_template="${items_text}"
    )
    with sync_session_factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None
        delivery.payload_snapshot = {"digest": True}
        session.commit()

        items = [
            AlertDeliveryItem(
                id=uuid.uuid4(),
                delivery_id=delivery.id,
                scope_type="event",
                scope_ref=f"event-{index}",
                scope_name=f"main:tap:snippet:{index:03d}",
                bucket=datetime(2026, 9, 14, 12, tzinfo=UTC),
                direction="drop",
                actual_count=1.0,
                expected_count=2.0,
                absolute_delta=1.0,
                percent_delta=50.0,
            )
            for index in range(4)
        ]
        delivered_ids: set[uuid.UUID] = set()
        snapshot: dict = {"digest": True, "telegram_message_parts": 7}

        snapshot = _record_delivered_items(
            session,
            delivery,
            payload_snapshot=snapshot,
            delivered_ids=delivered_ids,
            items=items[:3],
        )
        assert snapshot[TELEGRAM_PARTS_DELIVERED_KEY] == 1
        assert len(snapshot[TELEGRAM_DELIVERED_ITEM_IDS_KEY]) == 3

        snapshot = _record_delivered_items(
            session,
            delivery,
            payload_snapshot=snapshot,
            delivered_ids=delivered_ids,
            items=items[3:],
        )

    assert snapshot[TELEGRAM_PARTS_DELIVERED_KEY] == 2
    assert len(snapshot[TELEGRAM_DELIVERED_ITEM_IDS_KEY]) == 4
    assert _read_delivered_part_count(snapshot) == 2
    # The plan is left where it was, and is not mistaken for the count.
    assert snapshot["telegram_message_parts"] == 7
    assert _read_delivered_part_count({"telegram_message_parts": 7}) == 0
    assert _read_delivered_part_count({TELEGRAM_PARTS_DELIVERED_KEY: True}) == 0
    assert _read_delivered_part_count({TELEGRAM_PARTS_DELIVERED_KEY: -3}) == 0
    assert _read_delivered_part_count({TELEGRAM_PARTS_DELIVERED_KEY: "2"}) == 0
    assert _read_delivered_part_count(None) == 0
