"""Settings are written in one place per scope; ``/settings`` only reads."""

from __future__ import annotations

from tripl.main import app

_ORG_FREE_READS = {
    "/api/v1/settings/ai/defaults",
    "/api/v1/settings/photo-limits",
    "/api/v1/settings/row-limits",
}


def test_the_org_free_settings_surface_is_three_reads() -> None:
    paths = {
        path: set(operations)
        for path, operations in app.openapi()["paths"].items()
        if path == "/api/v1/settings" or path.startswith("/api/v1/settings/")
    }

    assert paths == {path: {"get"} for path in _ORG_FREE_READS}
