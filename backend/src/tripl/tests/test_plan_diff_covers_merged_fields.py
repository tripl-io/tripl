"""Whatever a merge writes onto main, the branch diff shows and a revert undoes."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from tripl.services import plan_revision_service as revisions
from tripl.services._plan_branch_three_way_model import CHANGE_KEYS
from tripl.services.plan_branch_conflicts import MAIN_WINS_FIELDS
from tripl.services.plan_branch_revert_service import _PLAIN_ATTRS
from tripl.tests.test_plan_branch_revert import _branch, _diff, _revert, _seed

_DIFF_KEYS: dict[str, tuple[str, ...]] = {
    "event_type": revisions._EVENT_TYPE_CHANGE_KEYS,
    "field_definition": revisions._FIELD_DEFINITION_CHANGE_KEYS,
    "event": revisions._EVENT_CHANGE_KEYS,
    "variable": revisions._VARIABLE_CHANGE_KEYS,
    "meta_field": revisions._META_FIELD_CHANGE_KEYS,
    "relation": revisions._RELATION_CHANGE_KEYS,
}
# Diffed fields a revert puts back in a branch of its own, or refuses by name (photos).
_NOT_A_PLAIN_WRITE: dict[str, set[str]] = {
    "event": {
        "sunset_at",
        "superseded_by",
        "owner_id",
        "field_values",
        "meta_values",
        "tags",
        "photos",
    },
    "variable": {"event_value_overrides"},
}


@pytest.mark.parametrize("entity_type", sorted(CHANGE_KEYS))
def test_every_merged_field_is_diffed_and_every_diffed_field_reverts(entity_type: str) -> None:
    diffed = set(_DIFF_KEYS[entity_type])
    # Catalog position is the one thing a merge moves without a diff row.
    assert set(CHANGE_KEYS[entity_type]) - MAIN_WINS_FIELDS <= diffed
    assert diffed == set(_PLAIN_ATTRS[entity_type]) | _NOT_A_PLAIN_WRITE.get(entity_type, set())


@pytest.mark.asyncio
@pytest.mark.parametrize("entity_type", ["event_type", "field_definition", "meta_field"])
async def test_a_relabel_on_a_branch_is_in_its_diff_and_reverts(
    client: AsyncClient, entity_type: str
) -> None:
    slug = f"relabel-{entity_type.replace('_', '-')}"
    await _seed(client, slug)
    root = f"/api/v1/projects/{slug}"
    created = await client.post(
        f"{root}/meta-fields",
        json={"name": "jira", "display_name": "Jira ticket", "field_type": "string"},
    )
    assert created.status_code == 201, created.text
    branch_id = await _branch(client, slug)

    listing = "meta-fields" if entity_type == "meta_field" else "event-types"
    row = (await client.get(f"{root}/{listing}?branch={branch_id}")).json()[0]
    path = f"{root}/{listing}/{row['id']}"
    if entity_type == "field_definition":
        path = f"{path}/fields"
        row = (await client.get(f"{path}?branch={branch_id}")).json()[0]
        path = f"{path}/{row['id']}"
    edited = await client.patch(f"{path}?branch={branch_id}", json={"display_name": "Relabelled"})
    assert edited.status_code == 200, edited.text

    entries = (await _diff(client, slug, branch_id))["entries"]
    assert [
        (e["entity_type"], e["name"], [(c["field"], c["before"], c["after"])])
        for e in entries
        for c in e["field_changes"]
    ] == [(entity_type, row["name"], [("display_name", row["display_name"], "Relabelled")])]

    reverted = await _revert(
        client,
        slug,
        branch_id,
        entity_type=entity_type,
        name=row["name"],
        parent=entries[0]["parent"],
        field="display_name",
    )
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()["entries"] == []
