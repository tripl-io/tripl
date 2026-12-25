"""The seasonality heatmap answers only for the scopes a scan stores volumes for."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from tripl.models.domain_enums import MetricScopeType
from tripl.tests.test_signal_verdicts import _seed

_VOLUME = {MetricScopeType.project_total, MetricScopeType.event_type, MetricScopeType.event}


async def test_every_other_scope_is_a_422_whatever_its_ref(client: AsyncClient) -> None:
    seeded = await _seed(client, "seasonality-scopes")
    url = f"/api/v1/projects/{seeded.slug}/scans/{seeded.ids['scan_config_id']}/seasonality"
    refs = {
        MetricScopeType.project_total: seeded.ids["scan_config_id"],
        MetricScopeType.event_type: seeded.ids["event_type_id"],
        MetricScopeType.event: seeded.ids["event_id"],
    }
    for scope in MetricScopeType:
        for ref in ("abc", str(uuid.uuid4())) if scope not in _VOLUME else (refs[scope],):
            resp = await client.get(url, params={"scope_type": scope.value, "scope_ref": ref})
            assert resp.status_code == (200 if scope in _VOLUME else 422), (scope, ref, resp.text)


@pytest.mark.parametrize("scope", ["event", "event_type"])
async def test_a_ref_that_is_no_id_is_a_422(client: AsyncClient, scope: str) -> None:
    seeded = await _seed(client, f"seasonality-ref-{scope.replace('_', '-')}")
    resp = await client.get(
        f"/api/v1/projects/{seeded.slug}/scans/{seeded.ids['scan_config_id']}/seasonality",
        params={"scope_type": scope, "scope_ref": "abc"},
    )
    assert resp.status_code == 422, resp.text
