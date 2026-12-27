"""What one merge does to main, row by row.

Each case names the edits of both sides after the cut and EVERY change the
merge then makes to main (``_merge_world`` holds the plan and the notation).
What a case does not list stayed as it was, main's own later edits included.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event_type import EventType
from tripl.models.user import User
from tripl.services.plan.plan_entity_columns import COLUMNS
from tripl.tests._merge_world import (
    Side,
    Step,
    World,
    add,
    ask,
    attach,
    changes,
    detach,
    drop,
    edit,
    forget_origins,
    move,
    override,
    rename_variable,
    repoint,
    say,
    unsay,
    watch,
)
from tripl.tests.conftest import TestSessionLocal


@dataclass(frozen=True)
class Case:
    """``take`` is the side every conflict is settled with; None means there is none."""

    lands: dict[str, Any]
    branch: tuple[Step, ...] = ()
    main: tuple[Step, ...] = ()
    seed: tuple[Step, ...] = ()
    take: str | None = None


ONE = "0 one: c1(r1) c2"
TWO = "1 two"
NEW_TYPE = {"display_name": "fresh"}
NEW_FIELD = {"field_type": "string", "sensitivity": "none"}

EVENTS = {
    "a status moves forward": Case(
        branch=(edit("buy", status="live"),),
        lands={"buy/status": "live"},
    ),
    "a merge never archives, the rest of the edit lands": Case(
        branch=(edit("buy", status="archived", title="t"),),
        main=(edit("buy", description="m"),),
        lands={"buy/title": "t"},
    ),
    "a renamed event keeps its row, its references and its status": Case(
        branch=(edit("buy", name="purchase", status="draft"),),
        lands={"buy/name": "purchase"},
    ),
    "an event created archived arrives archived": Case(
        branch=(add("old", status="archived"),),
        lands={"+old": {"status": "archived"}},
    ),
    "an event moved to another type is a new row, and references follow": Case(
        branch=(edit("buy", type="@misc", fields={"misc.x": "1"}),),
        lands={
            "buy": None,
            "+buy": {
                "source_name": "buy",
                "status": "in_review",
                "type": "@misc",
                "fields": {"misc.x": "1"},
                "meta": [("#team", "core")],
                "tags": ["a"],
                "last_seen": "2026-01-02",
                "photos": ["0 +one: +c1(+r1) +c2", "1 +two"],
            },
            "refund/successor": "+buy",
            "$currency/overrides": {"+buy": ["usd"]},
        },
    ),
    "a deleted event takes its discussion, its references and nothing else": Case(
        branch=(drop("buy"),),
        lands={"buy": None, "refund/successor": None, "$currency/overrides": None},
    ),
    "two events swap names": Case(
        branch=(
            edit("buy", name="parked"),
            edit("login", name="buy"),
            edit("parked", name="login"),
        ),
        lands={"buy/name": "login", "login/name": "buy"},
    ),
    "an event re-added under its scan identity is the same row, bare": Case(
        branch=(drop("buy"), add("again", source_name="buy")),
        lands={
            "buy/name": "again",
            "buy/fields": None,
            "buy/meta": None,
            "buy/tags": None,
            "buy/photos": None,
            "refund/successor": None,
            "$currency/overrides": None,
        },
    ),
    "values, tags and repeated meta values": Case(
        branch=(
            edit(
                "buy",
                fields={"track.name": "n", "track.url": "u"},
                tags=["b", "z"],
                meta=[("#team", "x"), ("#team", "y")],
            ),
        ),
        main=(edit("buy", title="m"),),
        lands={
            "buy/fields": {"track.name": "n", "track.url": "u"},
            "buy/tags": ["b", "z"],
            "buy/meta": [("#team", "x"), ("#team", "y")],
        },
    ),
    "cleared values, tags and meta values": Case(
        branch=(edit("buy", fields={}, tags=[], meta=[]),),
        main=(edit("buy", title="m"),),
        lands={"buy/fields": None, "buy/tags": None, "buy/meta": None},
    ),
}

SUCCESSORS = {
    "to an event of this merge, and between two of them": Case(
        branch=(add("n1"), add("n2"), edit("n1", successor="n2"), edit("buy", successor="n1")),
        lands={"+n1": {"successor": "+n2"}, "+n2": {}, "buy/successor": "+n1"},
    ),
    "to an event under a type of this merge": Case(
        branch=(add("@fresh"), add("new", type="@fresh"), edit("buy", successor="new")),
        lands={"+@fresh": NEW_TYPE, "+new": {"type": "+@fresh"}, "buy/successor": "+new"},
    ),
    "to an event of this merge, without origin ids": Case(
        branch=(forget_origins, add("new"), edit("buy", successor="new")),
        lands={"+new": {}, "buy/successor": "+new"},
    ),
    "to an event main renamed": Case(
        branch=(edit("login", successor="buy"),),
        main=(edit("buy", name="purchase"),),
        lands={"login/successor": "purchase"},
    ),
    "cleared": Case(
        branch=(edit("refund", successor=None),),
        lands={"refund/successor": None},
    ),
    "moved by main only": Case(
        branch=(edit("refund", title="b"),),
        main=(edit("refund", successor="login"),),
        lands={"refund/title": "b"},
    ),
}

TYPES_AND_FIELDS = {
    "a type arrives with everything under it": Case(
        branch=(
            add("@fresh"),
            add("fresh.f"),
            add("new", type="@fresh", fields={"fresh.f": "${currency}"}, meta=[("#team", "z")]),
            add("fresh.f->track.name"),
            override("$currency", "new", "eur"),
        ),
        lands={
            "+@fresh": NEW_TYPE,
            "+fresh.f": {"display_name": "f", **NEW_FIELD},
            "+new": {
                "type": "+@fresh",
                "fields": {"+fresh.f": "${currency}"},
                "meta": [("#team", "z")],
            },
            "+fresh.f->track.name": {"relation_type": "belongs_to"},
            "$currency/overrides": {"buy": ["usd"], "+new": ["eur"]},
        },
    ),
    "a type goes with everything under it": Case(
        branch=(drop("track.name->misc.x"), drop("ping"), drop("@misc")),
        lands={"@misc": None, "misc.x": None, "ping": None, "track.name->misc.x": None},
    ),
    "a field arrives with the values events hold for it": Case(
        branch=(
            add("track.extra"),
            edit("buy", fields={"track.name": "${currency}", "track.extra": "e"}),
        ),
        main=(edit("login", title="m"),),
        lands={
            "+track.extra": {"display_name": "extra", **NEW_FIELD},
            "buy/fields": {"track.name": "${currency}", "+track.extra": "e"},
        },
    ),
    "a field goes with its values and its relation": Case(
        branch=(drop("track.name"),),
        lands={"track.name": None, "buy/fields": None, "track.name->misc.x": None},
    ),
    "a relation main re-pointed outlives the branch's deletion of it": Case(
        branch=(drop("track.name->misc.x"),),
        main=(repoint("track.name->misc.x", "track.url->misc.x"),),
        lands={},
    ),
    "a relation both sides re-pointed is main's and the branch's": Case(
        branch=(repoint("track.name->misc.x", "track.name->track.url"),),
        main=(repoint("track.name->misc.x", "track.url->misc.x"),),
        lands={"+track.name->track.url": {"relation_type": "belongs_to"}},
    ),
    "a meta field arrives with values, another goes with them": Case(
        branch=(add("#area"), drop("#team"), edit("buy", meta=[("#area", "pay")])),
        lands={
            "+#area": {
                "display_name": "area",
                "field_type": "string",
                "allow_multiple": True,
                "sensitivity": "none",
            },
            "#team": None,
            "buy/meta": [("+#area", "pay")],
        },
    ),
}

VARIABLES = {
    "a rename moves the row and the tokens naming it": Case(
        branch=(rename_variable("currency", "money"),),
        lands={"$currency/name": "money", "buy/fields": {"track.name": "${money}"}},
    ),
    "a rename onto a name another rename left": Case(
        branch=(rename_variable("country", "region"), rename_variable("currency", "country")),
        main=(edit("$currency", description="m"),),
        lands={
            "$country/name": "region",
            "$currency/name": "country",
            "buy/fields": {"track.name": "${country}"},
        },
    ),
    "a variable re-added under its scan identity is the same row": Case(
        branch=(drop("$currency"), add("$coin", source_name="S"), override("$coin", "buy", "usd")),
        lands={"$currency/name": "coin", "buy/fields": {"track.name": "${coin}"}},
    ),
    "main's own values follow a variable the branch renamed": Case(
        branch=(rename_variable("currency", "money"),),
        main=(
            edit("login", fields={"track.name": "${currency}"}),
            add("late", meta=[("#team", "${currency}")]),
        ),
        lands={
            "$currency/name": "money",
            "buy/fields": {"track.name": "${money}"},
            "login/fields": {"track.name": "${money}"},
            "late/meta": [("#team", "${money}")],
        },
    ),
    "a value naming a new variable under the name a rename left": Case(
        branch=(
            rename_variable("currency", "money"),
            add("$currency"),
            edit("buy", fields={"track.name": "${currency}"}),
        ),
        main=(edit("login", fields={"track.name": "${currency}"}),),
        lands={
            "$currency/name": "money",
            "+$currency": {"variable_type": "string"},
            "login/fields": {"track.name": "${money}"},
        },
    ),
    "two variables swap names": Case(
        branch=(
            rename_variable("currency", "parked"),
            rename_variable("country", "currency"),
            rename_variable("parked", "country"),
        ),
        main=(edit("login", fields={"track.name": "${currency}-${country}"}),),
        lands={
            "$currency/name": "country",
            "$country/name": "currency",
            "buy/fields": {"track.name": "${country}"},
            "login/fields": {"track.name": "${country}-${currency}"},
        },
    ),
    "an override edited, on a renamed event and one of this merge": Case(
        branch=(
            edit("buy", name="purchase"),
            add("new"),
            override("$currency", "purchase", "eur"),
            override("$currency", "new", "gbp"),
        ),
        lands={
            "buy/name": "purchase",
            "+new": {},
            "$currency/overrides": {"buy": ["eur"], "+new": ["gbp"]},
        },
    ),
    "an override removed": Case(
        branch=(override("$currency", "buy"),),
        lands={"$currency/overrides": None},
    ),
    "main's new override beside a branch edit of the variable": Case(
        branch=(edit("$currency", description="b"),),
        main=(override("$currency", "login", "gbp"),),
        lands={"$currency/description": "b"},
    ),
    "an override without origin ids": Case(
        branch=(forget_origins, override("$currency", "login", "eur")),
        lands={"$currency/overrides": {"buy": ["usd"], "login": ["eur"]}},
    ),
}

PHOTOS = {
    "a photo arrives with its discussion": Case(
        branch=(
            attach("buy", "three", 2),
            say("buy", "three", "b1"),
            say("buy", "three", "b2", to="b1"),
        ),
        lands={"buy/photos": [ONE, TWO, "2 +three: +b1(+b2)"]},
    ),
    "a removed photo takes what main said about it since": Case(
        branch=(detach("buy", "one"),),
        main=(say("buy", "one", "m1", to="c1"),),
        lands={"buy/photos": [TWO]},
    ),
    "main's new photo stays while the branch talks about another": Case(
        branch=(say("buy", "one", "b1"),),
        main=(attach("buy", "three", 2),),
        lands={"buy/photos": ["0 one: +b1 c1(r1) c2", TWO, "2 three"]},
    ),
    "a comment on a photo main removed goes with the photo": Case(
        branch=(say("buy", "one", "b1"),),
        main=(detach("buy", "one"),),
        lands={},
    ),
    "main's move stays under a branch comment": Case(
        branch=(say("buy", "one", "b1"),),
        main=(move("buy", "one", 9),),
        lands={"buy/photos": [TWO, "9 one: +b1 c1(r1) c2"]},
    ),
    "a moved photo keeps its row and main's comment": Case(
        branch=(move("buy", "one", 5),),
        main=(say("buy", "one", "m1"),),
        lands={"buy/photos": [TWO, "5 one: c1(r1) c2 m1"]},
    ),
    "both sides answer one comment": Case(
        branch=(say("buy", "one", "b1", to="c1"),),
        main=(say("buy", "one", "m1", to="c1"),),
        lands={"buy/photos": ["0 one: c1(+b1 m1 r1) c2", TWO]},
    ),
    "the same text by one author on both sides is one comment": Case(
        branch=(say("buy", "one", "x"),),
        main=(say("buy", "one", "x"),),
        lands={},
    ),
    "a comment the branch deleted stays under main's answer to it": Case(
        branch=(unsay("buy", "one", "c1"),),
        main=(say("buy", "one", "m1", to="c1"),),
        lands={"buy/photos": ["0 one: c1(m1) c2", TWO]},
    ),
    "of a repeated attachment one copy goes": Case(
        seed=(attach("buy", "one", 7), say("buy", "one@7", "copy")),
        branch=(detach("buy", "one@7"),),
        lands={"buy/photos": [ONE, TWO]},
    ),
    "photos of an event of this merge": Case(
        branch=(add("new"), attach("new", "three", 0), say("new", "three", "b1")),
        lands={"+new": {"photos": ["0 +three: +b1"]}},
    ),
    "photos of a renamed event": Case(
        branch=(
            edit("buy", name="purchase"),
            attach("purchase", "three", 2),
            say("purchase", "one", "b1"),
        ),
        main=(say("buy", "one", "m1"),),
        lands={
            "buy/name": "purchase",
            "buy/photos": ["0 one: +b1 c1(r1) c2 m1", TWO, "2 +three"],
        },
    ),
    "photos without origin ids": Case(
        branch=(forget_origins, detach("buy", "two"), say("buy", "one", "b1")),
        main=(say("buy", "one", "m1"),),
        lands={"buy/photos": ["0 one: +b1 c1(r1) c2 m1"]},
    ),
}

HANDED_OVER = {
    "a new event's discussion and a muted watcher": Case(
        branch=(
            add("new"),
            ask("new", "q"),
            ask("new", "a", to="q"),
            watch("new", "manual", muted=True),
        ),
        lands={"+new": {"thread": "q(a)", "watchers": ["manual muted"]}},
    ),
    "a renamed event without origin ids": Case(
        branch=(
            forget_origins,
            edit("buy", name="purchase"),
            ask("purchase", "q"),
            watch("purchase", "manual"),
        ),
        lands={"buy/name": "purchase", "buy/thread": "q", "buy/watchers": ["manual"]},
    ),
    "one user watching both rows": Case(
        branch=(watch("buy", "manual"),),
        main=(watch("buy", "owner"),),
        lands={"buy/watchers": ["manual+owner"]},
    ),
    "an event both sides created, muted on one": Case(
        branch=(add("new"), ask("new", "b"), watch("new", "manual", muted=True)),
        main=(add("new"), ask("new", "m"), watch("new", "owner")),
        lands={"new/thread": "b m", "new/watchers": ["manual+owner muted"]},
    ),
}

BOTH_DESCRIBE = {"branch": edit("buy", description="b"), "main": edit("buy", description="m")}

CHOSEN = {
    "main's description, with its own references": Case(
        branch=(BOTH_DESCRIBE["branch"], edit("login", title="b")),
        main=(
            BOTH_DESCRIBE["main"],
            override("$currency", "login", "gbp"),
            edit("login", successor="buy"),
        ),
        take="ours",
        lands={"login/title": "b"},
    ),
    "the branch's description beside main's own references": Case(
        branch=(forget_origins, BOTH_DESCRIBE["branch"]),
        main=(
            BOTH_DESCRIBE["main"],
            add("late"),
            override("$currency", "late", "gbp"),
            edit("login", successor="late"),
        ),
        take="theirs",
        lands={"buy/description": "b"},
    ),
    "the branch's overrides replace main's": Case(
        branch=(override("$currency", "refund", "eur"),),
        main=(override("$currency", "login", "gbp"),),
        take="theirs",
        lands={"$currency/overrides": {"buy": ["usd"], "refund": ["eur"]}},
    ),
    "a variable without a scan identity main began to use stays beside its new name": Case(
        seed=(add("$hand"), edit("login", fields={"track.name": "${hand}"})),
        branch=(rename_variable("hand", "hand2"),),
        main=(add("late", fields={"track.name": "${hand}"}),),
        take="ours",
        lands={"+$hand2": {"variable_type": "string"}, "login/fields": {"track.name": "${hand2}"}},
    ),
    "a use of a hand-made variable main moved from one event to another is a new use": Case(
        seed=(add("$hand"), edit("login", fields={"track.name": "${hand}"})),
        branch=(rename_variable("hand", "hand2"),),
        main=(drop("login"), add("late", fields={"track.name": "${hand}"})),
        take="ours",
        lands={"+$hand2": {"variable_type": "string"}},
    ),
    "the branch's photos replace main's, main's comments stay": Case(
        branch=(detach("buy", "two"), say("buy", "one", "b1")),
        main=(attach("buy", "three", 2), say("buy", "one", "m1")),
        take="theirs",
        lands={"buy/photos": ["0 one: +b1 c1(r1) c2 m1"]},
    ),
    "the type the branch deleted goes with main's new event": Case(
        branch=(drop("@misc"),),
        main=(add("late", type="@misc"),),
        take="theirs",
        lands={
            "@misc": None,
            "misc.x": None,
            "ping": None,
            "late": None,
            "track.name->misc.x": None,
        },
    ),
    "the type the branch deleted stays with all main has": Case(
        branch=(drop("@misc"),),
        main=(add("late", type="@misc"),),
        take="ours",
        lands={},
    ),
    "the type main deleted takes the branch's new event along": Case(
        branch=(add("new", type="@misc"), ask("new", "q"), edit("login", title="b")),
        main=(drop("@misc"),),
        take="ours",
        lands={"login/title": "b"},
    ),
    "the event main deleted comes back whole": Case(
        branch=(attach("buy", "three", 2),),
        main=(drop("buy"),),
        take="theirs",
        lands={
            "+buy": {
                "source_name": "buy",
                "status": "in_review",
                "fields": {"track.name": "${currency}"},
                "meta": [("#team", "core")],
                "tags": ["a"],
                "last_seen": "2026-01-02",
                "photos": ["0 +one: +c1(+r1) +c2", "1 +two", "2 +three"],
            },
            "refund/successor": "+buy",
            "$currency/overrides": {"+buy": ["usd"]},
        },
    ),
}

GROUPS = {
    "event": EVENTS,
    "successor": SUCCESSORS,
    "type": TYPES_AND_FIELDS,
    "variable": VARIABLES,
    "photo": PHOTOS,
    "handover": HANDED_OVER,
    "choice": CHOSEN,
}


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(case, id=f"{group}: {name}")
        for group, cases in GROUPS.items()
        for name, case in cases.items()
    ],
)
async def test_a_merge_changes_main_by_exactly_this(client: AsyncClient, case: Case) -> None:
    world = World(client, "rules")
    await world.start(seed=case.seed, branch=case.branch, main=case.main)
    before = await world.view()

    merged = await world.merge(case.take)

    assert merged.status_code == 200, merged.text
    assert changes(before, await world.view()) == case.lands
    assert await world.merges() == 1


@pytest.mark.parametrize(
    ("branch", "main"),
    [
        ((add("b", source_name="X"),), (add("m", source_name="X"),)),
        ((add("$b", source_name="X"),), (add("$m", source_name="X"),)),
    ],
    ids=["event", "variable"],
)
async def test_two_new_rows_with_one_scan_identity_leave_main_as_it_is(
    client: AsyncClient, branch: tuple[Step, ...], main: tuple[Step, ...]
) -> None:
    world = World(client, "rules")
    await world.start(branch=(edit("buy", title="b"), detach("buy", "one"), *branch), main=main)
    before = await world.view()

    refused = await world.merge()

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["merge_constraint_violation"] is True
    assert await world.view() == before
    assert await world.merges() == 0


async def test_an_event_under_a_type_of_another_branch_is_refused_by_name(
    client: AsyncClient,
) -> None:
    async def under_mains_type(side: Side) -> None:
        types = select(EventType.id).where(EventType.branch_id != side.branch_id)
        lost = await side.get("lost")
        lost.event_type_id = await side.session.scalar(types.where(EventType.name == "track"))

    world = World(client, "rules")
    await world.start(branch=(edit("buy", title="b"), add("lost"), under_mains_type))
    before = await world.view()

    refused = await world.merge()

    assert refused.status_code == 409, refused.text
    assert "event 'lost' is parented by" in refused.json()["detail"]
    assert await world.view() == before


# Every authored column but the name, with a value a bare row does not hold.
AUTHORED: dict[str, dict[str, Any]] = {
    "@track": {"display_name": "D", "description": "d", "color": "#0000bb", "order": 7},
    "track.name": {
        "display_name": "D",
        "field_type": "enum",
        "is_required": True,
        "enum_options": ["x"],
        "description": "d",
        "order": 7,
        "sensitivity": "pii",
        "contract_required_max_null_rate": 0.1,
        "contract_regex": "^d",
        "contract_min_value": 1.0,
        "contract_max_value": 9.0,
        "contract_max_bad_rate": 0.3,
    },
    "#team": {
        "display_name": "D",
        "field_type": "url",
        "is_required": True,
        "allow_multiple": False,
        "enum_options": ["x"],
        "default_value": "x",
        "link_template": "https://d/{value}",
        "order": 7,
        "sensitivity": "pii",
    },
    "$currency": {
        "variable_type": "json",
        "source_name": "T",
        "description": "d",
        "allowed_values": ["x"],
        "bindings": ["col"],
        "excluded_from_scans": True,
        "json_schema": {"type": "object"},
    },
    "login": {
        "source_name": "T",
        "title": "D",
        "description": "d",
        "status": "live",
        "sunset_at": datetime(2031, 3, 1, tzinfo=UTC),
        "order": 7,
        "owner_id": "the user",
        "reviewed": True,
        "metric_breakdown_columns": ["col"],
        "required_presence_threshold": 0.5,
    },
    "track.name->misc.x": {"relation_type": "parent_of", "description": "d"},
}


@pytest.mark.parametrize("branch_part", [0, 1])
async def test_every_authored_column_lands_beside_mains_edits_of_the_others(
    client: AsyncClient, branch_part: int
) -> None:
    """The branch writes every second column of a row and main the rest."""
    async with TestSessionLocal() as session:
        user_id = (await session.scalars(select(User.id))).one()
    authored = {
        key: {name: user_id if value == "the user" else value for name, value in row.items()}
        for key, row in AUTHORED.items()
    }

    def half(part: int) -> tuple[Step, ...]:
        # The two columns a conflict compares as one value are one side's.
        names = {
            key: [name for name in row if name != "json_schema"] for key, row in authored.items()
        }
        chosen = {key: row[part::2] for key, row in names.items()}
        if "variable_type" in chosen["$currency"]:
            chosen["$currency"].append("json_schema")
        return tuple(
            edit(key, **{name: authored[key][name] for name in row}) for key, row in chosen.items()
        )

    world = World(client, "rules")
    await world.start(branch=half(branch_part), main=half(1 - branch_part))

    merged = await world.merge()

    assert merged.status_code == 200, merged.text
    rows = await world.rows()
    assert {rows[key][0] for key in AUTHORED} == set(COLUMNS)
    for key, values in authored.items():
        entity_type, row = rows[key]
        assert values.keys() == COLUMNS[entity_type].keys() - {"name"}
        held = {name: getattr(row, name) for name in values}
        if held.get("sunset_at") is not None:
            held["sunset_at"] = held["sunset_at"].replace(tzinfo=UTC)
        assert held == values
