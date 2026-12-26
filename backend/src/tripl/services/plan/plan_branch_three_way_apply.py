"""The plan an "Update from main" would leave on a branch, built from snapshots.

``plan_branch_update_apply.apply_update_plan`` writes a three-way plan's
``Op``s onto the branch's ROWS. ``apply_ops`` here plays the same ops onto a
deep copy of the branch SNAPSHOT instead and returns the payload the branch
would snapshot to afterwards, without touching the database. A branch check
(``plan_branch_merged_plan_service``) validates against that payload: the
branch as it will be once main's later changes are in.

It follows ``apply_update_plan`` step for step, in the same order, so the two
cannot answer differently: deletions (children first, with their cascades),
renames (variables carrying their ``${token}``s along), creations parents
first, field writes and origin links, then the fields that name other rows.
A change to ``_Applier`` / ``apply_update_plan`` must be made here too;
``test_plan_branch_three_way_apply`` runs both on the same branches and
compares the results.

References are held by event id while the ops run, the way the rows hold them:
a snapshot names an override's event by ``(event type, event name)`` and a
successor by ``"type.name"``, and names move. Main's references are placed the
way the applier places them, through main's event id and the branch copy that
carries it as ``origin_id`` (``_Applier.branch_events_for``), so an override main added
on an event the branch renamed still lands on that event. The names are
written back from the ids at the end.

``apply_ops`` plays a merge as well (``placed``): the target is then main and
the item side the branch, as ``_MergeApplier`` writes it.

Rows a snapshot cannot tell apart stay as they are spelled: namesake events
(two events of one type sharing a name) on either side, where the database
would know the row by id and a snapshot does not. The applier refuses such an
update outright (409), and the planner names it as a blocker first.

Pure: snapshot dicts and ops in, a new snapshot dict out; the inputs are
never modified.
"""

from __future__ import annotations

import copy
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from tripl.services.plan.plan_branch_three_way_model import Op
from tripl.services.plan.plan_branch_three_way_refs import dotted, retoken_values

# ``plan_branch_update_apply._DEFERRED_FIELDS``: written once every row exists.
_DEFERRED_FIELDS = frozenset({"superseded_by", "event_value_overrides"})

# Private keys an override carries while the ops run: the event it is on.
_EVENT = "_event_id"

_COLLECTIONS = ("event_types", "events", "variables", "meta_fields", "relations")


def _key(item: Mapping[str, Any]) -> tuple[str, str]:
    return (str(item.get("event_type_name") or ""), str(item.get("name")))


def _override_key(override: Mapping[str, Any]) -> tuple[str, str]:
    return (str(override.get("event_type_name") or ""), str(override.get("event_name")))


def _unique(pairs: Iterable[tuple[Any, str]]) -> dict[Any, str]:
    """``key -> id`` for every key exactly one row holds; namesakes name no row."""
    pairs = list(pairs)
    counts = Counter(key for key, _id in pairs)
    return {key: row_id for key, row_id in pairs if counts[key] == 1}


class _Merged:
    """The branch snapshot being rewritten, with references held by id."""

    def __init__(
        self,
        branch: Mapping[str, Any],
        main: Mapping[str, Any],
        *,
        origins_complete: bool,
        placed: Mapping[str, str] | None,
    ) -> None:
        state = copy.deepcopy(dict(branch))
        self.rest = {k: v for k, v in state.items() if k not in _COLLECTIONS}
        self.types: dict[str, dict[str, Any]] = {
            str(item["id"]): item for item in state.get("event_types", [])
        }
        self.events: dict[str, dict[str, Any]] = {
            str(item["id"]): item for item in state.get("events", [])
        }
        self.variables: dict[str, dict[str, Any]] = {
            str(item["id"]): item for item in state.get("variables", [])
        }
        self.meta_fields: dict[str, dict[str, Any]] = {
            str(item["id"]): item for item in state.get("meta_fields", [])
        }
        self.relations: dict[str, dict[str, Any]] = {
            str(item["id"]): item for item in state.get("relations", [])
        }
        # field definition id -> its event type's id, so finding one is a
        # lookup rather than a scan of every type's fields per op.
        self.field_owner: dict[str, str] = {
            str(fd.get("id")): type_id
            for type_id, item in self.types.items()
            for fd in item.get("field_definitions") or []
        }
        self.origins_complete = origins_complete
        self.placed = placed

        # The branch's own references, by id where the name names one row.
        by_key = _unique((_key(item), event_id) for event_id, item in self.events.items())
        by_dotted = _unique((dotted(item), event_id) for event_id, item in self.events.items())
        for variable in self.variables.values():
            for override in variable.get("event_value_overrides") or []:
                override[_EVENT] = by_key.get(_override_key(override))
        # event id -> successor id (None: none). An event missing here keeps the
        # successor it spells: one naming a namesake, which no id stands for.
        self.successor: dict[str, str | None] = {}
        for event_id, item in self.events.items():
            spelled = item.get("superseded_by")
            if not spelled:
                self.successor[event_id] = None
            elif str(spelled) in by_dotted:
                self.successor[event_id] = by_dotted[str(spelled)]

        # Main's rows, read the way the applier reads main's database rows.
        self.main_events = {str(item["id"]): item for item in main.get("events", [])}
        self.main_variables = {str(item["id"]): item for item in main.get("variables", [])}
        self.main_event_by_key = _unique(
            (_key(item), event_id) for event_id, item in self.main_events.items()
        )
        self.main_event_by_dotted = _unique(
            (dotted(item), event_id) for event_id, item in self.main_events.items()
        )
        self._origin_index: dict[str, list[str]] | None = None
        self._type_index: dict[str, list[dict[str, Any]]] | None = None

    # -- lookups -------------------------------------------------------------

    def type_named(self, name: str) -> dict[str, Any] | None:
        return next((item for item in self.types.values() if item.get("name") == name), None)

    def field_row(self, field_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        event_type = self.types.get(self.field_owner.get(field_id, ""))
        if event_type is None:
            return None
        for fd in event_type.get("field_definitions") or []:
            if str(fd.get("id")) == field_id:
                return event_type, fd
        return None

    def events_of_type(self, type_id: str) -> list[dict[str, Any]]:
        """The events of one event type, from an index rebuilt after events come or go."""
        if self._type_index is None:
            index: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for event in self.events.values():
                index[str(event.get("event_type_id"))].append(event)
            self._type_index = index
        return self._type_index.get(type_id, [])

    def row(self, entity_type: str, item: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """The branch row ``item`` stands for, or None once it is gone."""
        if item is None or item.get("id") is None:
            return None
        item_id = str(item["id"])
        if entity_type == "field_definition":
            found = self.field_row(item_id)
            return found[1] if found is not None else None
        table = {
            "event_type": self.types,
            "event": self.events,
            "variable": self.variables,
            "meta_field": self.meta_fields,
            "relation": self.relations,
        }[entity_type]
        return table.get(item_id)

    # -- deletions (``_Applier.delete``) -------------------------------------

    def delete_events(self, event_ids: Iterable[str]) -> None:
        doomed = {event_id for event_id in event_ids if event_id in self.events}
        if not doomed:
            return
        for event_id in doomed:
            del self.events[event_id]
            self.successor.pop(event_id, None)
        self._type_index = None
        for variable in self.variables.values():
            overrides = variable.get("event_value_overrides") or []
            variable["event_value_overrides"] = [
                o for o in overrides if o.get(_EVENT) not in doomed
            ]
        # A successor into a deleted event clears (``ON DELETE SET NULL``).
        for event_id, successor in list(self.successor.items()):
            if successor in doomed:
                self.successor[event_id] = None

    def delete_fields(self, field_ids: Iterable[str]) -> None:
        """Field definitions, with their relations and values, one pass per event type."""
        doomed: dict[str, set[str]] = defaultdict(set)  # type id -> field names
        ends: set[tuple[Any, Any]] = set()
        gone: set[str] = set()
        for field_id in field_ids:
            found = self.field_row(field_id)
            if found is None:
                continue
            event_type, fd = found
            doomed[str(event_type["id"])].add(str(fd.get("name")))
            ends.add((event_type.get("name"), fd.get("name")))
            gone.add(field_id)
            self.field_owner.pop(field_id, None)
        if not doomed:
            return
        self._drop_relations(
            lambda rel: (
                (rel.get("source_event_type_name"), rel.get("source_field_name")) not in ends
                and (rel.get("target_event_type_name"), rel.get("target_field_name")) not in ends
            )
        )
        for type_id, names in doomed.items():
            event_type = self.types[type_id]
            for event in self.events_of_type(type_id):
                event["field_values"] = [
                    v for v in event.get("field_values") or [] if v.get("field_name") not in names
                ]
            event_type["field_definitions"] = [
                fd
                for fd in event_type.get("field_definitions") or []
                if str(fd.get("id")) not in gone
            ]

    def _drop_relations(self, keep: Any) -> None:
        self.relations = {rid: rel for rid, rel in self.relations.items() if keep(rel)}

    def delete(self, op: Op) -> None:
        entity_type = op.entity_type
        row = self.row(entity_type, op.branch)
        if row is None:
            return
        row_id = str(row["id"])
        if entity_type == "event_type":
            name = row.get("name")
            self._drop_relations(
                lambda rel: (
                    name
                    not in (rel.get("source_event_type_name"), rel.get("target_event_type_name"))
                )
            )
            self.delete_events([str(event["id"]) for event in self.events_of_type(row_id)])
            for fd in self.types[row_id].get("field_definitions") or []:
                self.field_owner.pop(str(fd.get("id")), None)
            del self.types[row_id]
        elif entity_type == "field_definition":
            self.delete_fields([row_id])
        elif entity_type == "meta_field":
            for event in self.events.values():
                event["meta_values"] = [
                    v
                    for v in event.get("meta_values") or []
                    if v.get("meta_field_name") != row.get("name")
                ]
            del self.meta_fields[row_id]
        elif entity_type == "event":
            self.delete_events([row_id])
        elif entity_type == "variable":
            del self.variables[row_id]
        else:
            del self.relations[row_id]

    # -- fitting (``_Applier.fit_values``) -------------------------------------

    def fit_values(self, item: Mapping[str, Any], event_type_name: str) -> dict[str, Any]:
        event_type = self.type_named(event_type_name)
        field_names = {fd.get("name") for fd in (event_type or {}).get("field_definitions") or []}
        meta_names = {mf.get("name") for mf in self.meta_fields.values()}
        return {
            **item,
            "field_values": [
                v for v in item.get("field_values") or [] if v.get("field_name") in field_names
            ],
            "meta_values": [
                v for v in item.get("meta_values") or [] if v.get("meta_field_name") in meta_names
            ],
        }

    def relation_ends_exist(self, item: Mapping[str, Any]) -> bool:
        for side in ("source", "target"):
            event_type = self.type_named(str(item.get(f"{side}_event_type_name")))
            names = {fd.get("name") for fd in (event_type or {}).get("field_definitions") or []}
            if item.get(f"{side}_field_name") not in names:
                return False
        return True

    # -- creations (``_Applier.create``) -----------------------------------------

    def create(self, op: Op) -> dict[str, Any] | None:
        """Main's item built on the branch, under main's id; None where it cannot hang."""
        entity_type = op.entity_type
        assert op.main is not None
        item: dict[str, Any] = copy.deepcopy(dict(op.main))
        item_id = str(item["id"])
        if entity_type == "event_type":
            item["field_definitions"] = []
            self.types[item_id] = item
        elif entity_type == "meta_field":
            self.meta_fields[item_id] = item
        elif entity_type == "variable":
            # Overrides name events this update may not have created yet.
            item["event_value_overrides"] = []
            self.variables[item_id] = item
        elif entity_type == "field_definition":
            event_type = self.type_named(str(item.pop("_et")))
            if event_type is None:
                return None
            event_type.setdefault("field_definitions", []).append(item)
            self.field_owner[item_id] = str(event_type["id"])
        elif entity_type == "event":
            event_type = self.type_named(str(item["event_type_name"]))
            if event_type is None:
                return None
            item = self.fit_values(item, str(item["event_type_name"]))
            item["event_type_id"] = event_type["id"]
            self.link_origin(item)
            # The successor follows with the deferred fields, by main's id.
            item["superseded_by"] = None
            self.successor[item_id] = None
            self.events[item_id] = item
            self._origin_index = None
            self._type_index = None
        else:
            if not self.relation_ends_exist(item):
                return None
            for side in ("source", "target"):
                event_type = self.type_named(str(item[f"{side}_event_type_name"]))
                assert event_type is not None
                item[f"{side}_event_type_id"] = event_type["id"]
            self.link_origin(item)
            self.relations[item_id] = item
        return item

    def link_origin(self, item: dict[str, Any]) -> None:
        """A created copy names its original; main's rows are their own (``origin_of``)."""
        if self.placed is None:
            item["origin_id"] = item["id"]
        else:
            item.pop("origin_id", None)

    # -- writes (``write_snapshot_fields``) ----------------------------------------

    def write(self, entity_type: str, row: dict[str, Any], item: Mapping[str, Any], f: str) -> None:
        if entity_type == "variable" and f == "variable_type":
            # One value in two columns (``comparable_field``): the write carries both.
            row["variable_type"] = item.get("variable_type")
            row["json_schema"] = copy.deepcopy(item.get("json_schema"))
            return
        row[f] = copy.deepcopy(item.get(f))

    # -- references by main's id -------------------------------------------------

    def _origins(self) -> dict[str, list[str]]:
        if self._origin_index is None:
            index: dict[str, list[str]] = defaultdict(list)
            for event_id, item in self.events.items():
                if item.get("origin_id"):
                    index[str(item["origin_id"])].append(event_id)
            self._origin_index = index
        return self._origin_index

    def branch_event_for(self, main_event_id: str | None) -> str | None:
        """``_Applier.branch_events_for``, one id: the branch copy of main's event, by origin.

        By name only on a branch opened before origin ids, among rows no origin
        claims; where several share it the applier refuses the whole update,
        and here nothing is placed.
        """
        if main_event_id is None:
            return None
        if self.placed is not None:
            landed = self.placed.get(main_event_id, main_event_id)
            return landed if landed in self.events else None
        copies = self._origins().get(main_event_id, [])
        if len(copies) == 1:
            return copies[0]
        if copies or self.origins_complete:
            return None
        main_event = self.main_events.get(main_event_id)
        if main_event is None:
            return None
        namesakes = [
            event_id
            for event_id, item in self.events.items()
            if not item.get("origin_id") and _key(item) == _key(main_event)
        ]
        return namesakes[0] if len(namesakes) == 1 else None

    def write_successor(self, row: dict[str, Any], item: Mapping[str, Any]) -> None:
        main_event = self.main_events.get(str(item.get("id")), item)
        spelled = main_event.get("superseded_by")
        main_id = self.main_event_by_dotted.get(str(spelled)) if spelled else None
        row_id = str(row["id"])
        if self.placed is not None and spelled and main_id is None:
            # Namesakes: the merge follows the row's id, which no snapshot tells.
            self.successor.pop(row_id, None)
            row["superseded_by"] = spelled
            return
        target = self.branch_event_for(main_id)
        self.successor[row_id] = target if target != row_id else None

    def write_overrides(
        self,
        row: dict[str, Any],
        item: Mapping[str, Any],
        only: Iterable[str] | None = None,
        keep: Iterable[str] = (),
    ) -> None:
        main_variable = self.main_variables.get(str(item.get("id")), item)
        wanted = {str(i) for i in only} if only is not None else None
        placed: list[dict[str, Any]] = []
        for override in main_variable.get("event_value_overrides") or []:
            main_id = self.main_event_by_key.get(_override_key(override))
            if wanted is not None and main_id not in wanted:
                continue
            target = self.branch_event_for(main_id)
            if target is not None or (self.placed is not None and main_id is None):
                placed.append({**copy.deepcopy(override), _EVENT: target})
        kept = {str(event_id) for event_id in keep}
        placed = [entry for entry in placed if entry[_EVENT] not in kept]
        placed_ids = {entry[_EVENT] for entry in placed}

        def cleared(override: Mapping[str, Any]) -> bool:
            event_id = override.get(_EVENT)
            if event_id in kept:
                return False
            return wanted is None or event_id in placed_ids

        row["event_value_overrides"] = [
            o for o in row.get("event_value_overrides") or [] if not cleared(o)
        ] + placed

    # -- the result ----------------------------------------------------------------

    def payload(self) -> dict[str, Any]:
        """The snapshot, references spelled by name again, in the snapshot's order."""
        type_name = {type_id: str(item.get("name")) for type_id, item in self.types.items()}
        for event in self.events.values():
            event["event_type_name"] = type_name.get(
                str(event.get("event_type_id")), event.get("event_type_name")
            )
        for event_id, event in self.events.items():
            if event_id not in self.successor:
                continue
            successor = self.events.get(self.successor[event_id] or "")
            event["superseded_by"] = dotted(successor) if successor is not None else None
        live_keys = {_key(item) for item in self.events.values()}
        for variable in self.variables.values():
            overrides: list[dict[str, Any]] = []
            for override in variable.get("event_value_overrides") or []:
                event_id = override.pop(_EVENT, None)
                if event_id is not None:
                    target = self.events.get(event_id)
                    if target is None:
                        continue
                    override["event_type_name"], override["event_name"] = _key(target)
                elif _override_key(override) not in live_keys:
                    continue
                overrides.append(override)
            overrides.sort(
                key=lambda o: (
                    str(o.get("event_type_name") or ""),
                    str(o.get("event_name") or ""),
                    json.dumps(o.get("values"), default=str),
                    bool(o.get("required")),
                )
            )
            variable["event_value_overrides"] = [
                {
                    "event_type_name": o.get("event_type_name"),
                    "event_name": o.get("event_name"),
                    "values": o.get("values"),
                    "required": bool(o.get("required", False)),
                }
                for o in overrides
            ]
        for event_type in self.types.values():
            event_type["field_definitions"] = sorted(
                event_type.get("field_definitions") or [], key=lambda fd: str(fd.get("name"))
            )
        return {
            **self.rest,
            "event_types": sorted(self.types.values(), key=lambda item: str(item.get("name"))),
            "events": sorted(
                self.events.values(), key=lambda item: (*_key(item), str(item.get("id")))
            ),
            "variables": sorted(self.variables.values(), key=lambda item: str(item.get("name"))),
            "meta_fields": sorted(
                self.meta_fields.values(), key=lambda item: str(item.get("name"))
            ),
            "relations": sorted(
                self.relations.values(),
                key=lambda r: (
                    str(r.get("source_event_type_name")),
                    str(r.get("source_field_name")),
                    str(r.get("target_event_type_name")),
                    str(r.get("target_field_name")),
                    str(r.get("id")),
                ),
            ),
        }


def apply_ops(  # noqa: C901
    branch: Mapping[str, Any],
    main: Mapping[str, Any],
    ops: Sequence[Op],
    *,
    origins_complete: bool = True,
    placed: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The branch snapshot ``branch`` with ``ops`` applied, as ``apply_update_plan`` would.

    ``main`` is main's snapshot the ops were planned against. Event types,
    variables, meta fields and events this creates carry main's ids (a created
    event also names it as its ``origin_id``, as the applier's copy does);
    the branch's own rows keep theirs.

    ``placed`` makes it a merge: ``branch`` is main's snapshot, ``main`` the
    branch's, ``ops`` a ``Landing``'s, and ``placed`` maps each paired branch
    event to its row on main. The result is main after the merge, except for
    photos, which the merge combines and this copies whole.
    """
    state = _Merged(branch, main, origins_complete=origins_complete, placed=placed)

    # 1. Deletions, children first. Main's event and field deletions each go
    # in one pass: one event sweeps every override and successor, one field
    # every event of its type, so a call per op would cost (rows deleted) x
    # (rows of the plan).
    for entity_type in ("relation", "event", "field_definition", "meta_field", "variable"):
        if entity_type in ("event", "field_definition"):
            doomed = [
                state.row(entity_type, op.branch)
                for op in ops
                if op.kind == "delete" and op.entity_type == entity_type
            ]
            ids = [str(row["id"]) for row in doomed if row is not None]
            if entity_type == "event":
                state.delete_events(ids)
            else:
                state.delete_fields(ids)
            continue
        for op in ops:
            if op.kind == "delete" and op.entity_type == entity_type:
                state.delete(op)
    for op in ops:
        if op.kind == "delete" and op.entity_type == "event_type":
            state.delete(op)

    # 2. Renames; a variable's carries its ``${token}``s along in the branch's
    # own values, before main's (which already name the new tokens) land.
    variable_renames: dict[str, str] = {}
    for op in ops:
        if op.kind != "write" or "name" not in op.fields or op.main is None:
            continue
        assert op.branch is not None
        if op.entity_type == "variable":
            variable_renames[str(op.branch["name"])] = str(op.main["name"])
            continue
        row = state.row(op.entity_type, op.branch)
        if row is not None:
            row["name"] = op.main["name"]
    if variable_renames:
        held = {str(item.get("name")) for item in state.variables.values()}
        moving = {old: new for old, new in variable_renames.items() if old in held}
        for variable in state.variables.values():
            name = str(variable.get("name"))
            if name in moving:
                variable["name"] = moving[name]
        # The branch's values name the new tokens already, so a merge carries none.
        for event in state.events.values() if placed is None else ():
            for f in ("field_values", "meta_values"):
                if isinstance(event.get(f), list):
                    event[f] = retoken_values(event[f], variable_renames)

    # 3. Additions, parents first.
    deferred: list[tuple[str, dict[str, Any], Mapping[str, Any], list[str], tuple[str, ...]]] = []
    for group in (
        ("event_type", "meta_field", "variable"),
        ("field_definition",),
        ("event",),
        ("relation",),
    ):
        for op in ops:
            if op.kind != "create" or op.entity_type not in group or op.main is None:
                continue
            row = state.create(op)
            if row is None:
                continue
            if op.entity_type == "event" and op.main.get("superseded_by"):
                deferred.append(("event", row, op.main, ["superseded_by"], ()))
            elif op.entity_type == "variable" and op.main.get("event_value_overrides"):
                deferred.append(("variable", row, op.main, ["event_value_overrides"], ()))

    # 4. Field writes on paired rows, then the origin links.
    for op in ops:
        if op.kind != "write" or op.main is None:
            continue
        fields = [f for f in op.fields if f != "name"]
        if not fields:
            continue
        row = state.row(op.entity_type, op.branch)
        if row is None:
            continue
        item: Mapping[str, Any] = op.main
        if op.entity_type == "event":
            item = state.fit_values(item, str(item["event_type_name"]))
        for f in fields:
            if f not in _DEFERRED_FIELDS:
                state.write(op.entity_type, row, item, f)
        later = [f for f in fields if f in _DEFERRED_FIELDS]
        if later:
            deferred.append((op.entity_type, row, item, later, op.keep))
    for op in ops:
        if op.kind != "origin":
            continue
        row = state.row(op.entity_type, op.branch)
        if row is None:
            continue
        if op.main is not None:
            row["origin_id"] = str(op.main["id"])
        else:
            row.pop("origin_id", None)
        state._origin_index = None

    # 5. Fields that name other rows, by main's ids.
    for entity_type, row, item, later, keep in deferred:
        for f in later:
            if entity_type == "event" and f == "superseded_by":
                state.write_successor(row, item)
            elif entity_type == "variable" and f == "event_value_overrides":
                state.write_overrides(row, item, keep=keep)
    for op in ops:
        if op.kind != "link" or op.main is None:
            continue
        row = state.row(op.entity_type, op.branch)
        if row is None:
            continue
        if op.entity_type == "variable":
            state.write_overrides(row, op.main, only=op.targets)
        elif state.successor.get(str(row["id"]), "spelled") is None:
            state.write_successor(row, op.main)
    return state.payload()
