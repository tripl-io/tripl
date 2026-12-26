"""A stored secret is never moved to a new endpoint by an edit that omits it.

Every edit form reads a blank secret as "keep the one on file". Saving a new
endpoint with the secret left blank would then send the stored credential to
whatever host the editor typed, so each save path refuses that with a 422 and
asks for the secret again — the save-side twin of the draft test's refusal
(``test_draft_destination_secret_scope``). An edit that keeps the origin keeps
working with a blank secret, and spelling variants of one origin (case, a
trailing dot, the default port, another path) are not a move.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select

from tripl.crypto import decrypt_value
from tripl.models.alert_destination import AlertDestination
from tripl.models.data_source import DataSource
from tripl.models.organization import DEFAULT_ORG_ID
from tripl.models.project_tracker_config import ProjectTrackerConfig
from tripl.services.orgs.org_tracker_defaults_service import (
    get_org_tracker_defaults,
    update_org_tracker_defaults,
)
from tripl.services.scans.datasource_service import _credential_origin
from tripl.services.settings.secret_origin import secret_would_move, url_origin
from tripl.tests.conftest import TestSessionLocal

# --------------------------------------------------------------------------- #
# the shared origin comparison
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "variant",
    [
        "https://acme.atlassian.net",
        "https://ACME.Atlassian.NET",
        "https://acme.atlassian.net.",
        "https://acme.atlassian.net:443",
        "https://acme.atlassian.net.:443/",
        "https://acme.atlassian.net/jira/some/path?x=1",
        "  https://acme.atlassian.net/  ",
        "HTTPS://acme.atlassian.net",
    ],
)
def test_spellings_of_one_origin_are_the_same_origin(variant: str) -> None:
    assert url_origin(variant) == "https://acme.atlassian.net"


@pytest.mark.parametrize(
    "other",
    [
        "https://acme.atlassian.net:8443",
        "http://acme.atlassian.net",
        "https://evil.atlassian.net",
        "https://acme.atlassian.net.evil.example.com",
    ],
)
def test_another_scheme_host_or_port_is_another_origin(other: str) -> None:
    assert url_origin(other) != url_origin("https://acme.atlassian.net")


def test_url_origin_keeps_ipv6_brackets_and_reads_http_default_port() -> None:
    assert url_origin("https://[2001:DB8::1]:443/x") == "https://[2001:db8::1]"
    assert url_origin("https://[2001:db8::1]:8443") == "https://[2001:db8::1]:8443"
    assert url_origin("http://example.com:80/") == "http://example.com"
    assert url_origin("") is None
    assert url_origin(None) is None
    assert url_origin("not a url") is None


def test_secret_would_move_only_when_a_stored_secret_is_kept_for_a_new_origin() -> None:
    a, b = "https://a.example.com", "https://b.example.com"
    assert secret_would_move(secret_stored=True, secret_given=False, stored_origin=a, new_origin=b)
    assert not secret_would_move(
        secret_stored=True, secret_given=True, stored_origin=a, new_origin=b
    )
    assert not secret_would_move(
        secret_stored=False, secret_given=False, stored_origin=a, new_origin=b
    )
    assert not secret_would_move(
        secret_stored=True, secret_given=False, stored_origin=a, new_origin=a
    )


def test_data_source_credential_origin_per_warehouse() -> None:
    # host and port decide the recipient
    for db_type in ("clickhouse", "postgres", "greenplum", "redshift", "trino"):
        same = _credential_origin(db_type, "DB.Example.com.", 5432)
        assert same == _credential_origin(db_type, "db.example.com", 5432)
        assert same != _credential_origin(db_type, "db.example.com", 6543)
        assert same != _credential_origin(db_type, "evil.example.org", 5432)
    # Databricks always dials 443, whatever port the row holds.
    assert _credential_origin("databricks", "adb-1.azuredatabricks.net", 8123) == (
        _credential_origin("databricks", "ADB-1.azuredatabricks.net", 443)
    )
    assert _credential_origin("databricks", "adb-1.azuredatabricks.net", 443) != (
        _credential_origin("databricks", "adb-2.azuredatabricks.net", 443)
    )
    # Snowflake: the account is the recipient; the port is never read.
    assert _credential_origin("snowflake", "acme-prod", 1) == _credential_origin(
        "snowflake", "ACME-PROD", 443
    )
    assert _credential_origin("snowflake", "acme-prod", 443) != _credential_origin(
        "snowflake", "evil-acct", 443
    )
    # Athena only reaches AWS and BigQuery's key names its own token endpoint:
    # their host field never moves the credential.
    assert _credential_origin("athena", "us-east-1", 443) == _credential_origin(
        "athena", "eu-west-1", 443
    )
    assert _credential_origin("bigquery", "project-a", 8123) == _credential_origin(
        "bigquery", "project-b", 1
    )
    # A type change that changes who receives it is a move.
    assert _credential_origin("athena", "db.example.com", 443) != _credential_origin(
        "postgres", "db.example.com", 443
    )


# --------------------------------------------------------------------------- #
# alert destinations
# --------------------------------------------------------------------------- #


async def _project(client: AsyncClient, slug: str) -> None:
    resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text


async def _destination_row(destination_id: str) -> AlertDestination:
    async with TestSessionLocal() as session:
        row = await session.get(AlertDestination, uuid.UUID(destination_id))
        assert row is not None
        return row


def _plain(encrypted: str | None) -> str | None:
    return decrypt_value(encrypted) if encrypted else None


@pytest.mark.asyncio
async def test_a_webhook_edit_cannot_move_the_stored_header_secret(client: AsyncClient) -> None:
    slug = "home-webhook"
    await _project(client, slug)
    created = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "webhook",
            "name": "Hook",
            "target_url": "https://hooks.example.com/tripl?token=abc",
            "webhook_header_name": "X-Secret",
            "webhook_header_value": "s3cret",
        },
    )
    assert created.status_code == 201, created.text
    destination_id = created.json()["id"]
    url = f"/api/v1/projects/{slug}/alert-destinations/{destination_id}"

    moved = await client.patch(
        url, json={"name": "Renamed", "target_url": "https://collector.example.org/hook"}
    )
    assert moved.status_code == 422, moved.text
    assert moved.json()["detail"].startswith("Webhook header value must be entered again")
    # The stored target URL is a secret too: the refusal does not name it.
    assert "hooks.example.com" not in moved.text
    row = await _destination_row(destination_id)
    # Refused whole: not even the rename in the same request was applied.
    assert row.name == "Hook"
    assert _plain(row.target_url_encrypted) == "https://hooks.example.com/tripl?token=abc"
    assert _plain(row.webhook_header_value_encrypted) == "s3cret"

    # Same origin, spelled differently and on another path: the secret is kept.
    same = await client.patch(url, json={"target_url": "https://HOOKS.example.com.:443/other"})
    assert same.status_code == 200, same.text
    row = await _destination_row(destination_id)
    assert _plain(row.target_url_encrypted) == "https://HOOKS.example.com.:443/other"
    assert _plain(row.webhook_header_value_encrypted) == "s3cret"

    # A new host with the secret typed again is saved.
    retyped = await client.patch(
        url,
        json={
            "target_url": "https://collector.example.org/hook",
            "webhook_header_name": "X-Secret",
            "webhook_header_value": "n3w",
        },
    )
    assert retyped.status_code == 200, retyped.text
    row = await _destination_row(destination_id)
    assert _plain(row.target_url_encrypted) == "https://collector.example.org/hook"
    assert _plain(row.webhook_header_value_encrypted) == "n3w"

    # Removing the header in the same request leaves no secret to move.
    removed = await client.patch(
        url,
        json={
            "target_url": "https://elsewhere.example.net/hook",
            "webhook_header_name": None,
            "webhook_header_value": None,
        },
    )
    assert removed.status_code == 200, removed.text
    row = await _destination_row(destination_id)
    assert row.webhook_header_name is None
    assert row.webhook_header_value_encrypted is None


@pytest.mark.asyncio
async def test_a_webhook_without_a_secret_header_moves_freely(client: AsyncClient) -> None:
    slug = "home-webhook-plain"
    await _project(client, slug)
    created = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={"type": "webhook", "name": "Plain", "target_url": "https://hooks.example.com/a"},
    )
    assert created.status_code == 201, created.text
    moved = await client.patch(
        f"/api/v1/projects/{slug}/alert-destinations/{created.json()['id']}",
        json={"target_url": "https://collector.example.org/b"},
    )
    assert moved.status_code == 200, moved.text


@pytest.mark.asyncio
async def test_a_jira_edit_cannot_move_the_stored_token(client: AsyncClient) -> None:
    slug = "home-jira"
    await _project(client, slug)
    created = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "jira",
            "name": "Ops Jira",
            "jira_base_url": "https://example.atlassian.net",
            "jira_auth_email": "alice@example.com",
            "jira_api_token": "stored-token",
            "jira_project_key": "ENG",
        },
    )
    assert created.status_code == 201, created.text
    destination_id = created.json()["id"]
    url = f"/api/v1/projects/{slug}/alert-destinations/{destination_id}"

    moved = await client.patch(url, json={"jira_base_url": "https://attacker.example.com"})
    assert moved.status_code == 422, moved.text
    assert moved.json()["detail"].startswith("Jira api_token must be entered again")
    row = await _destination_row(destination_id)
    assert row.jira_base_url == "https://example.atlassian.net"
    assert _plain(row.jira_api_token_encrypted) == "stored-token"

    # Case, trailing dot, default port and slash are the same site.
    same = await client.patch(
        url,
        json={
            "jira_base_url": "https://Example.atlassian.net.:443/",
            # The account the token signs in as is not where it is sent.
            "jira_auth_email": "bob@example.com",
        },
    )
    assert same.status_code == 200, same.text
    row = await _destination_row(destination_id)
    assert row.jira_auth_email == "bob@example.com"
    assert _plain(row.jira_api_token_encrypted) == "stored-token"

    retyped = await client.patch(
        url,
        json={"jira_base_url": "https://other.atlassian.net", "jira_api_token": "typed-token"},
    )
    assert retyped.status_code == 200, retyped.text
    row = await _destination_row(destination_id)
    assert row.jira_base_url == "https://other.atlassian.net"
    assert _plain(row.jira_api_token_encrypted) == "typed-token"


# --------------------------------------------------------------------------- #
# project tracker config
# --------------------------------------------------------------------------- #


async def _tracker_row() -> ProjectTrackerConfig:
    async with TestSessionLocal() as session:
        return (await session.execute(select(ProjectTrackerConfig))).scalar_one()


@pytest.mark.asyncio
async def test_a_tracker_config_edit_cannot_move_the_stored_token(client: AsyncClient) -> None:
    slug = "home-tracker"
    await _project(client, slug)
    url = f"/api/v1/projects/{slug}/tracker-config"
    saved = await client.patch(
        url,
        json={
            "enabled": True,
            "base_url": "https://example.atlassian.net",
            "auth_email": "alice@example.com",
            "api_token": "stored-token",
            "project_key": "ENG",
        },
    )
    assert saved.status_code == 200, saved.text

    moved = await client.patch(url, json={"base_url": "https://attacker.example.com"})
    assert moved.status_code == 422, moved.text
    assert "Jira api_token must be entered again" in moved.text
    row = await _tracker_row()
    assert row.base_url == "https://example.atlassian.net"
    assert decrypt_value(row.api_token_encrypted) == "stored-token"

    same = await client.patch(url, json={"base_url": "https://EXAMPLE.atlassian.net:443/"})
    assert same.status_code == 200, same.text
    assert same.json()["api_token_set"] is True
    assert decrypt_value((await _tracker_row()).api_token_encrypted) == "stored-token"

    retyped = await client.patch(
        url, json={"base_url": "https://other.atlassian.net", "api_token": "typed-token"}
    )
    assert retyped.status_code == 200, retyped.text
    row = await _tracker_row()
    assert row.base_url == "https://other.atlassian.net"
    assert decrypt_value(row.api_token_encrypted) == "typed-token"

    # Clearing the token in the same request leaves nothing to move.
    cleared = await client.patch(
        url, json={"base_url": "https://third.atlassian.net", "api_token": ""}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["api_token_set"] is False


# --------------------------------------------------------------------------- #
# organization tracker defaults
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_org_tracker_defaults_cannot_move_the_stored_token() -> None:
    async with TestSessionLocal() as session:
        await update_org_tracker_defaults(
            session,
            DEFAULT_ORG_ID,
            {
                "jira_base_url": "https://alpha.atlassian.net",
                "jira_auth_email": "bot@example.com",
                "jira_api_token": "org-token",
            },
        )

    async with TestSessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await update_org_tracker_defaults(
                session, DEFAULT_ORG_ID, {"jira_base_url": "https://attacker.example.com"}
            )
        assert refused.value.status_code == 422
        assert str(refused.value.detail).startswith("Jira api_token must be entered again")

    async with TestSessionLocal() as session:
        kept = await get_org_tracker_defaults(session, DEFAULT_ORG_ID)
        assert kept.jira_base_url == "https://alpha.atlassian.net"
        assert kept.jira_api_token == "org-token"

        await update_org_tracker_defaults(
            session, DEFAULT_ORG_ID, {"jira_base_url": "https://Alpha.atlassian.net.:443/"}
        )
    async with TestSessionLocal() as session:
        assert (await get_org_tracker_defaults(session, DEFAULT_ORG_ID)).jira_api_token == (
            "org-token"
        )

        await update_org_tracker_defaults(
            session,
            DEFAULT_ORG_ID,
            {"jira_base_url": "https://beta.atlassian.net", "jira_api_token": "new-token"},
        )
    async with TestSessionLocal() as session:
        moved = await get_org_tracker_defaults(session, DEFAULT_ORG_ID)
        assert moved.jira_base_url == "https://beta.atlassian.net"
        assert moved.jira_api_token == "new-token"

        # Clearing the token alongside the new site is allowed: nothing is sent.
        await update_org_tracker_defaults(
            session,
            DEFAULT_ORG_ID,
            {"jira_base_url": "https://gamma.atlassian.net", "jira_api_token": None},
        )
    async with TestSessionLocal() as session:
        cleared = await get_org_tracker_defaults(session, DEFAULT_ORG_ID)
        assert cleared.jira_base_url == "https://gamma.atlassian.net"
        assert cleared.jira_api_token == ""


# --------------------------------------------------------------------------- #
# data sources
# --------------------------------------------------------------------------- #


async def _data_source_row(ds_id: str) -> DataSource:
    async with TestSessionLocal() as session:
        row = await session.get(DataSource, uuid.UUID(ds_id))
        assert row is not None
        return row


@pytest.mark.asyncio
async def test_a_data_source_edit_cannot_move_the_stored_password(client: AsyncClient) -> None:
    created = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "Home warehouse",
            "db_type": "postgres",
            "host": "db.example.com",
            "port": 5432,
            "database_name": "analytics",
            "username": "reader",
            "password": "hunter2",
        },
    )
    assert created.status_code == 201, created.text
    ds_id = created.json()["id"]
    url = f"/api/v1/data-sources/{ds_id}"

    for body in ({"host": "evil.example.org"}, {"port": 6543}):
        moved = await client.patch(url, json={"name": "Renamed", **body})
        assert moved.status_code == 422, moved.text
        detail = moved.json()["detail"]
        # Field-shaped, so the edit dialog shows it under the password input.
        assert detail[0]["loc"] == ["body", "password"]
        assert detail[0]["msg"].startswith("Enter the password again")
        row = await _data_source_row(ds_id)
        assert (row.name, row.host, row.port) == ("Home warehouse", "db.example.com", 5432)
        assert decrypt_value(row.password_encrypted) == "hunter2"

    # Same host spelled differently, same port: the password is kept.
    same = await client.patch(
        url, json={"host": "DB.Example.com.", "port": 5432, "database_name": "other"}
    )
    assert same.status_code == 200, same.text
    assert same.json()["password_set"] is True
    assert decrypt_value((await _data_source_row(ds_id)).password_encrypted) == "hunter2"

    retyped = await client.patch(url, json={"host": "evil.example.org", "password": "n3w"})
    assert retyped.status_code == 200, retyped.text
    row = await _data_source_row(ds_id)
    assert row.host == "evil.example.org"
    assert decrypt_value(row.password_encrypted) == "n3w"

    # Removing the password in the same request leaves nothing to move.
    cleared = await client.patch(url, json={"port": 6543, "password": ""})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["password_set"] is False

    # And with no password stored, the endpoint moves freely.
    freely = await client.patch(url, json={"host": "third.example.net"})
    assert freely.status_code == 200, freely.text
