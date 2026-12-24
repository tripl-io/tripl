"""A vetted ClickHouse connection never follows a redirect.

clickhouse-connect sends every request with ``PoolManager.request`` and no
``redirect`` argument, and urllib3's ``PoolManager.urlopen`` then follows a
3xx to whatever host ``Location`` names, resolved afresh. On a hosted instance
the registry connects to the address it vetted; a public "ClickHouse" that
answers ``307 Location: http://rabbitmq:15672/...`` must not get the request
re-sent to a host nobody vetted. Such a client gets its own pool that hands
the 3xx back. No connection is made here: the pools are faked.
"""

from __future__ import annotations

import socket
import uuid
from typing import Any

import pytest
from urllib3 import PoolManager

from tripl.config import settings
from tripl.core.adapters import clickhouse as ch
from tripl.core.adapters import registry
from tripl.models.data_source import DataSource
from tripl.services import safe_http

FIRST = "http://ch.example.com:8123/?query_id=1"
INTERNAL = "http://rabbitmq:15672/api/overview"


class _FakeResponse:
    # urllib3 reads ``response.retries`` as the default of ``kw.get`` while
    # following a redirect, so the attribute must exist even when unused.
    retries = None

    def __init__(self, status: int, location: str | None = None) -> None:
        self.status = status
        self._location = location
        # urllib3 2.8.1 reads ``response.headers.get("Retry-After")`` inside
        # ``Retry.get_retry_after`` while handling a redirect.
        self.headers: dict[str, str] = {}

    def get_redirect_location(self) -> str | bool:
        return self._location or False

    def drain_conn(self) -> None:
        return None


class _FakePool:
    def __init__(self, host: str, seen: list[str]) -> None:
        self._host = host
        self._seen = seen

    def urlopen(self, method: str, url: str, **_kw: Any) -> _FakeResponse:
        self._seen.append(self._host)
        if self._host == "ch.example.com":
            return _FakeResponse(307, INTERNAL)
        return _FakeResponse(200)

    def is_same_host(self, _url: str) -> bool:
        return False


def _wire(manager: PoolManager, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hosts the manager opens a pool for, in order."""
    seen: list[str] = []

    def connection_from_host(host: str | None, *_args: object, **_kwargs: object) -> _FakePool:
        return _FakePool(str(host), seen)

    monkeypatch.setattr(manager, "connection_from_host", connection_from_host)
    return seen


def _send(manager: PoolManager) -> Any:
    # The call clickhouse-connect makes (http_sync.HttpSyncBackend.request).
    return manager.request(
        "POST", FIRST, body=b"SELECT 1", headers={"Authorization": "Basic x"}, retries=1
    )


def test_urllib3_follows_the_redirect_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Why the driver needs its own pool: the stock manager goes to the internal host."""
    manager = PoolManager()
    seen = _wire(manager, monkeypatch)
    assert _send(manager).status == 200
    assert seen == ["ch.example.com", "rabbitmq"]


def test_the_no_redirect_pool_hands_the_3xx_back(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = ch._no_redirect_pool("ch.example.com")
    seen = _wire(manager, monkeypatch)
    assert _send(manager).status == 307
    assert seen == ["ch.example.com"]


def test_the_no_redirect_pool_checks_the_certificate_against_the_name() -> None:
    manager = ch._no_redirect_pool("ch.example.com")
    try:
        assert manager.connection_pool_kw["assert_hostname"] == "ch.example.com"
        assert manager.connection_pool_kw["server_hostname"] == "ch.example.com"
        assert manager.connection_pool_kw["cert_reqs"] == "CERT_REQUIRED"
    finally:
        ch._release_pool(manager)


class _FakeClient:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_the_adapter_hands_its_own_pool_to_the_driver_and_releases_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    client = _FakeClient()

    def get_client(**kwargs: Any) -> _FakeClient:
        captured.update(kwargs)
        return client

    monkeypatch.setattr(ch.clickhouse_connect, "get_client", get_client)
    adapter = ch.ClickHouseAdapter(
        host="8.8.4.4",
        port=8443,
        database="d",
        server_host_name="ch.example.com",
        follow_redirects=False,
    )
    pool = captured["pool_mgr"]
    assert isinstance(pool, ch._NoRedirectPoolManager)
    assert captured["server_host_name"] == "ch.example.com"
    assert "follow_redirects" not in captured
    cleared: list[bool] = []
    monkeypatch.setattr(pool, "clear", lambda: cleared.append(True))
    adapter.close()
    assert client.closed is True
    assert cleared == [True]


def test_the_pool_is_released_when_the_driver_fails_to_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pools: list[Any] = []

    def get_client(**kwargs: Any) -> Any:
        pools.append(kwargs["pool_mgr"])
        raise ConnectionError("refused")

    monkeypatch.setattr(ch.clickhouse_connect, "get_client", get_client)
    cleared: list[bool] = []
    monkeypatch.setattr(ch._NoRedirectPoolManager, "clear", lambda self: cleared.append(True))
    with pytest.raises(ConnectionError):
        ch.ClickHouseAdapter(host="8.8.4.4", port=8443, database="d", follow_redirects=False)
    assert len(pools) == 1
    assert cleared == [True]


def test_an_unvetted_adapter_keeps_the_drivers_own_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def get_client(**kwargs: Any) -> _FakeClient:
        captured.update(kwargs)
        return _FakeClient()

    monkeypatch.setattr(ch.clickhouse_connect, "get_client", get_client)
    ch.ClickHouseAdapter(host="clickhouse", port=8123, database="d").close()
    assert "pool_mgr" not in captured


# ── the registry asks for it whenever the address is vetted ─────────────────


def _source(host: str, port: int) -> DataSource:
    return DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host=host,
        port=port,
        database_name="analytics",
        username="reader",
        password_encrypted="",
        extra_params={},
    )


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def build(**kwargs: Any) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(ch, "ClickHouseAdapter", build)
    monkeypatch.setattr(registry, "decrypt_value", lambda _value: "pw")
    return seen


def test_a_hosted_clickhouse_source_does_not_follow_redirects(
    monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]
) -> None:
    monkeypatch.setattr(settings, "deployment_mode", "hosted")
    monkeypatch.setattr(
        safe_http,
        "_resolve",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.4.4", 8443))],
    )
    registry.build_adapter(_source("ch.example.com", 8443))
    assert captured["host"] == "8.8.4.4"
    assert captured["follow_redirects"] is False


def test_a_self_hosted_clickhouse_source_is_unchanged(captured: dict[str, Any]) -> None:
    registry.build_adapter(_source("clickhouse", 8123))
    assert captured["host"] == "clickhouse"
    assert captured["follow_redirects"] is True
