"""Event attachment uploads: what may be stored, how much, how fast, and how it is served.

* each organization holds at most ``PHOTO_ORG_QUOTA_MB`` of attachment blobs,
  counted per blob, and another organization's usage never counts;
* uploads are rate-limited per signed-in user;
* a declared JPEG, PNG, GIF or WebP must start with a known image signature,
  and is stored under the allowed type its bytes really are;
* the allow-list takes raster image types only, from the operator and from an
  organization;
* the download says what the bytes may do (inline, sandboxed, nosniff);
* a Figma link is validated as a whole URL, not a prefix.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import HTTPException
from httpx import AsyncClient, Response
from pydantic import ValidationError

from tripl.api.v1 import event_photos as event_photos_api
from tripl.config import Settings, refused_photo_mime, settings
from tripl.middleware.rate_limit import TokenBucketLimiter
from tripl.models.event import Event
from tripl.models.event_photo import EventPhoto
from tripl.models.organization import DEFAULT_ORG_ID, Organization
from tripl.services.events import event_photo_service
from tripl.services.orgs import org_settings_service
from tripl.services.orgs.photo_storage_service import operator_policy
from tripl.services.settings import app_settings_core, app_settings_service
from tripl.services.settings.app_settings_sources import resolve_settings
from tripl.storage.photo_storage import reset_photo_storage
from tripl.tests._event_seed import _setup_event
from tripl.tests.conftest import TestSessionLocal

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
_QUOTA_BYTES = 1024 * 1024


@pytest.fixture
def local_photos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The local backend, rooted in a directory of this test's own."""
    monkeypatch.setattr(settings, "photo_storage_backend", "local")
    monkeypatch.setattr(settings, "photo_local_dir", str(tmp_path))
    reset_photo_storage()
    yield tmp_path
    reset_photo_storage()


def _photos_url(slug: str, event_id: str) -> str:
    return f"/api/v1/projects/{slug}/events/{event_id}/photos"


def _stored_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file())


async def _upload(
    client: AsyncClient,
    slug: str,
    event_id: str,
    data: bytes = _PNG,
    *,
    filename: str = "shot.png",
    content_type: str = "image/png",
) -> Response:
    return await client.post(
        _photos_url(slug, event_id), files={"file": (filename, data, content_type)}
    )


async def _seed_blob(
    event_id: str,
    size: int,
    *,
    org_id: uuid.UUID = DEFAULT_ORG_ID,
    key: str | None = None,
) -> None:
    """An attachment row standing for a blob already stored for ``org_id``."""
    async with TestSessionLocal() as session:
        event = await session.get(Event, uuid.UUID(event_id))
        assert event is not None
        session.add(
            EventPhoto(
                project_id=event.project_id,
                event_id=event.id,
                original_filename="seeded.png",
                content_type="image/png",
                size_bytes=size,
                storage_backend="local",
                storage_key=key or f"orgs/{org_id}/events/{event.id}/{uuid.uuid4()}.png",
                storage_org_id=org_id,
            )
        )
        await session.commit()


async def _other_org() -> uuid.UUID:
    org_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(Organization(id=org_id, slug=f"quota-{org_id.hex[:8]}", name="Other"))
        await session.commit()
    return org_id


# ── per-organization quota ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("used", "expected"),
    [
        (_QUOTA_BYTES - len(_PNG) - 1, 201),
        (_QUOTA_BYTES - len(_PNG), 201),
        (_QUOTA_BYTES - len(_PNG) + 1, 413),
    ],
    ids=["below", "exactly-at", "one-byte-over"],
)
async def test_an_upload_past_the_organization_quota_is_refused(
    client: AsyncClient,
    local_photos: Path,
    monkeypatch: pytest.MonkeyPatch,
    used: int,
    expected: int,
) -> None:
    monkeypatch.setattr(settings, "photo_org_quota_mb", 1)
    slug, event_id = await _setup_event(client, slug="quota-edge")
    await _seed_blob(event_id, used)

    resp = await _upload(client, slug, event_id)

    assert resp.status_code == expected, resp.text
    if expected == 413:
        detail = resp.json()["detail"]
        assert "quota" in detail
        assert "1 MB" in detail
        assert _stored_files(local_photos) == []
    else:
        assert len(_stored_files(local_photos)) == 1


async def test_another_organizations_usage_does_not_count(
    client: AsyncClient, local_photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "photo_org_quota_mb", 1)
    slug, event_id = await _setup_event(client, slug="quota-other-org")
    other = await _other_org()
    await _seed_blob(event_id, _QUOTA_BYTES, org_id=other)

    resp = await _upload(client, slug, event_id)

    assert resp.status_code == 201, resp.text
    async with TestSessionLocal() as session:
        assert await event_photo_service.org_attachment_bytes(session, other) == _QUOTA_BYTES
        assert await event_photo_service.org_attachment_bytes(session, DEFAULT_ORG_ID) == len(_PNG)


async def test_a_zero_quota_is_unlimited(
    client: AsyncClient, local_photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "photo_org_quota_mb", 0)
    slug, event_id = await _setup_event(client, slug="quota-unlimited")
    await _seed_blob(event_id, 50 * _QUOTA_BYTES)

    resp = await _upload(client, slug, event_id)

    assert resp.status_code == 201, resp.text


async def test_usage_counts_a_shared_blob_once_and_no_figma_rows(client: AsyncClient) -> None:
    """Branch twins share their main photo's blob; a Figma row has none."""
    slug, event_id = await _setup_event(client, slug="quota-usage")
    shared_key = f"orgs/{DEFAULT_ORG_ID}/events/{event_id}/shared.png"
    await _seed_blob(event_id, 1000, key=shared_key)
    await _seed_blob(event_id, 1000, key=shared_key)
    await _seed_blob(event_id, 24)
    figma = await client.post(
        f"{_photos_url(slug, event_id)}/figma",
        json={"url": "https://www.figma.com/file/abc123/Flow", "title": "Flow"},
    )
    assert figma.status_code == 201, figma.text

    async with TestSessionLocal() as session:
        assert await event_photo_service.org_attachment_bytes(session, DEFAULT_ORG_ID) == 1024


def test_the_quota_setting_is_validated() -> None:
    assert Settings.model_fields["photo_org_quota_mb"].default == 5120
    assert Settings.model_fields["rate_limit_photo_upload_per_hour"].default == 300
    with pytest.raises(ValidationError):
        Settings(photo_org_quota_mb=-1)
    with pytest.raises(ValidationError):
        Settings(rate_limit_photo_upload_per_hour=-1)


# ── per-user rate limit ─────────────────────────────────────────────────────


async def test_uploads_are_rate_limited_per_user(
    client: AsyncClient, local_photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slug, event_id = await _setup_event(client, slug="upload-rate")
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(
        event_photos_api,
        "photo_upload_rate_limiter",
        TokenBucketLimiter(capacity=2, per_seconds=3600.0, name="photo_upload"),
    )

    statuses = [(await _upload(client, slug, event_id)).status_code for _ in range(2)]
    assert statuses == [201, 201]
    limited = await _upload(client, slug, event_id)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert len(_stored_files(local_photos)) == 2


# ── content signatures ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("content_type", "data"),
    [
        ("image/png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"),
        ("image/jpeg", b"\xff\xd8\xff\xe0\x00\x10JFIF"),
        ("image/jpg", b"\xff\xd8\xff\xe1\x00\x10Exif"),
        ("image/gif", b"GIF87a\x01\x00\x01\x00"),
        ("image/gif", b"GIF89a\x01\x00\x01\x00"),
        ("image/webp", b"RIFF\x24\x00\x00\x00WEBPVP8 "),
    ],
)
def test_each_signature_is_recognised(content_type: str, data: bytes) -> None:
    assert event_photo_service.content_matches_type(data, content_type)


@pytest.mark.parametrize(
    ("content_type", "data"),
    [
        ("image/png", b"GIF89a\x01\x00\x01\x00"),
        ("image/jpeg", b"\x89PNG\r\n\x1a\n\x00\x00"),
    ],
)
def test_a_mismatch_is_not_recognised(content_type: str, data: bytes) -> None:
    assert not event_photo_service.content_matches_type(data, content_type)


@pytest.mark.parametrize(
    ("content_type", "data"),
    [
        ("image/png", b"<html><script>alert(1)</script></html>"),
        ("image/gif", b"GIF90a\x01\x00"),
        ("image/webp", b"RIFF\x24\x00\x00\x00WAVEfmt "),
        ("image/webp", b"RIF"),
        ("image/png", b""),
    ],
)
def test_bytes_that_are_no_known_image_are_refused(content_type: str, data: bytes) -> None:
    assert event_photo_service.detected_image_type(data) is None
    with pytest.raises(HTTPException) as refused:
        event_photo_service.check_upload_content(data, content_type)
    assert refused.value.status_code == 415


@pytest.mark.parametrize(
    ("declared", "data", "stored"),
    [
        ("image/png", b"\x89PNG\r\n\x1a\n\x00\x00", "image/png"),
        ("image/jpeg", b"RIFF\x24\x00\x00\x00WEBPVP8 ", "image/webp"),
        ("image/jpeg", b"\x89PNG\r\n\x1a\n\x00\x00", "image/png"),
        ("image/png", b"\xff\xd8\xff\xe0\x00\x10JFIF", "image/jpeg"),
        ("image/webp", b"GIF89a\x01\x00\x01\x00", "image/gif"),
    ],
)
def test_an_allowed_image_with_the_wrong_extension_is_stored_as_what_it_is(
    declared: str, data: bytes, stored: str
) -> None:
    assert event_photo_service.check_upload_content(data, declared) == stored


def test_jpeg_bytes_take_the_jpg_spelling_when_only_that_one_is_allowed() -> None:
    policy = replace(operator_policy(), allowed_mime=("image/png", "image/jpg"))
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    assert event_photo_service.check_upload_content(jpeg, "image/png", policy) == "image/jpg"


def test_an_image_of_a_type_that_is_not_allowed_is_refused() -> None:
    policy = replace(operator_policy(), allowed_mime=("image/png", "image/jpeg"))
    gif = b"GIF89a\x01\x00\x01\x00"

    with pytest.raises(HTTPException) as refused:
        event_photo_service.check_upload_content(gif, "image/png", policy)

    assert refused.value.status_code == 415
    assert refused.value.detail == "The file's content is not image/png"


async def test_a_mislabelled_upload_is_stored_under_its_real_type(
    client: AsyncClient, local_photos: Path
) -> None:
    slug, event_id = await _setup_event(client, slug="upload-relabel")
    webp = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32

    resp = await _upload(
        client, slug, event_id, webp, filename="shot.jpg", content_type="image/jpeg"
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["content_type"] == "image/webp"
    [stored] = _stored_files(local_photos)
    assert stored.suffix == ".webp"
    assert stored.read_bytes() == webp


async def test_bytes_that_are_not_the_declared_image_are_not_stored(
    client: AsyncClient, local_photos: Path
) -> None:
    slug, event_id = await _setup_event(client, slug="upload-magic")
    svg = b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>"

    resp = await _upload(client, slug, event_id, svg, filename="shot.png")

    assert resp.status_code == 415, resp.text
    assert resp.json()["detail"] == "The file's content is not image/png"
    assert _stored_files(local_photos) == []
    listed = await client.get(_photos_url(slug, event_id))
    assert listed.json() == []


# ── the allow-list validator ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        "image/png,image/svg+xml",
        "image/png,text/html",
        "application/pdf",
        "image/*",
        "image/png, IMAGE/SVG+XML",
        "image/x-custom+xml",
    ],
)
def test_the_operator_allow_list_refuses_unsafe_types(value: str) -> None:
    with pytest.raises(ValidationError, match="raster image types only"):
        Settings(photo_allowed_mime=value)


def test_the_operator_allow_list_keeps_raster_types() -> None:
    value = "image/jpeg,image/png, IMAGE/GIF ,image/webp,image/avif"
    assert Settings(photo_allowed_mime=value).photo_allowed_mime == value
    assert refused_photo_mime(value.split(",")) == []


@pytest.mark.parametrize(
    ("stored", "applied_fields", "allowed"),
    [
        (
            "image/png, image/svg+xml,TEXT/HTML",
            {"hsts_enabled", "photo_allowed_mime"},
            "image/png",
        ),
        ("image/svg+xml", {"hsts_enabled"}, None),
    ],
)
def test_a_stored_unsafe_type_does_not_drop_the_other_startup_overrides(
    monkeypatch: pytest.MonkeyPatch,
    stored: str,
    applied_fields: set[str],
    allowed: str | None,
) -> None:
    """An allow-list saved before the raster-only rule loses only its unsafe entries."""
    overrides = {"hsts_enabled": True, "photo_allowed_mime": stored}
    monkeypatch.setattr(
        app_settings_service, "get_service_overrides_sync", lambda _session: overrides
    )
    env_allowed = settings.photo_allowed_mime
    monkeypatch.setattr(settings, "hsts_enabled", settings.hsts_enabled)
    monkeypatch.setattr(settings, "photo_allowed_mime", env_allowed)
    try:
        applied = app_settings_service.apply_startup_service_overrides(session=object())  # type: ignore[arg-type]
    finally:
        app_settings_core._ENV_BEFORE_STARTUP_APPLY.clear()

    assert set(applied) == applied_fields
    assert settings.hsts_enabled is True
    assert settings.photo_allowed_mime == (allowed or env_allowed)


@pytest.mark.parametrize("wanted", ["image/svg+xml", "text/html", "image/png,application/json"])
def test_an_organization_cannot_allow_an_unsafe_type(wanted: str) -> None:
    """Even when a stored operator override still lists it."""
    operator = resolve_settings(
        {"photo_allowed_mime": "image/png,image/svg+xml,text/html,application/json"}, None
    )

    with pytest.raises(HTTPException) as refused:
        org_settings_service._check_allowed_mime({"photo_allowed_mime": wanted}, operator)

    assert refused.value.status_code == 422
    assert "Only raster image types" in str(refused.value.detail)


def test_an_organization_can_narrow_to_raster_types() -> None:
    operator = resolve_settings({"photo_allowed_mime": "image/png,image/jpeg"}, None)
    org_settings_service._check_allowed_mime({"photo_allowed_mime": "image/png"}, operator)


def test_an_unsafe_type_is_refused_at_upload_whatever_the_policy() -> None:
    unsafe = replace(operator_policy(), allowed_mime=("image/png", "image/svg+xml"))

    assert event_photo_service.check_upload_content_type("image/png", unsafe) == "image/png"
    with pytest.raises(HTTPException) as refused:
        event_photo_service.check_upload_content_type("image/svg+xml", unsafe)
    assert refused.value.status_code == 415


# ── download headers ────────────────────────────────────────────────────────


async def test_the_download_is_inline_sandboxed_and_not_sniffed(
    client: AsyncClient, local_photos: Path
) -> None:
    slug, event_id = await _setup_event(client, slug="download-headers")
    uploaded = await _upload(client, slug, event_id, filename="screen shot.png")
    assert uploaded.status_code == 201, uploaded.text

    served = await client.get(uploaded.json()["url"])

    assert served.status_code == 200, served.text
    assert served.content == _PNG
    assert served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["content-security-policy"] == event_photo_service.DOWNLOAD_CSP
    assert "sandbox" in served.headers["content-security-policy"]
    assert "default-src 'none'" in served.headers["content-security-policy"]
    assert served.headers["content-disposition"] == (
        "inline; filename=\"screen_shot.png\"; filename*=UTF-8''screen%20shot.png"
    )
    assert served.headers["cache-control"] == "private, max-age=300"


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        ("shot.png", 'inline; filename="shot.png"'),
        (
            '../evil".png',
            "inline; filename=\"evil_.png\"; filename*=UTF-8''..%2Fevil%22.png",
        ),
        (
            "a\r\nSet-Cookie: x.png",
            'inline; filename="a__Set-Cookie__x.png"; '
            "filename*=UTF-8''a%0D%0ASet-Cookie%3A%20x.png",
        ),
        ("", 'inline; filename="00000000-0000-0000-0000-000000000001.png"'),
    ],
)
def test_the_disposition_filename_is_safe(original: str, expected: str) -> None:
    photo = EventPhoto(id=uuid.UUID(int=1), original_filename=original, content_type="image/png")
    assert event_photo_service.content_disposition(photo) == expected


# ── Figma links ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "https://www.figma.com/file/abc123/Onboarding",
        "https://figma.com/design/AbC_12-3/Checkout-Flow?node-id=12-34&t=xYz-0",
        "https://www.figma.com/proto/xyz/Flow?node-id=1-2&scaling=min-zoom#comments",
        "https://www.figma.com/board/KEY",
        "https://www.figma.com/community/file/1234567890/Design-System",
        "HTTPS://WWW.FIGMA.COM/FILE/abc123/Upper",
        "https://www.figma.com/design/abc123/Тест?node-id=1-2",
        "https://www.figma.com/file/abc123/é",
    ],
)
def test_real_figma_links_are_accepted(url: str) -> None:
    assert event_photo_service.is_figma_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.figma.com/file/abc123 trailing words",
        'https://www.figma.com/file/abc123/x"onmouseover="alert(1)',
        "https://www.figma.com/file/abc123/<script>",
        "https://www.figma.com/file/abc\t123",
        "https://www.figma.com/file/abc123\\@evil.example",
        "https://www.figma.com.evil.example/file/abc123",
        "https://evil.example/www.figma.com/file/abc123",
        "https://user:pass@www.figma.com/file/abc123",
        "https://www.figma.com:8443/file/abc123",
        "http://www.figma.com/file/abc123",
        "javascript://www.figma.com/file/abc123",
        "https://www.figma.com/files/abc123",
        "https://www.figma.com/file/",
        "https://www.figma.com/community/file",
        "https://www.figma.com/",
        "https://www.figma.com/file/ab%2Fc/x",
        "https://www.figma.com/file/abc123/a b",
        "https://www.figma.com/file/abc123/‮gnp.exe",
        "https://www.figma.com/file/abc123/a　b",
        "https://[www.figma.com/file/abc123",
        "https://www.figma．com/file/abc123",
        "https://www.figma.com＃@evil.example/file/abc123",
    ],
)
def test_other_urls_are_refused(url: str) -> None:
    assert not event_photo_service.is_figma_url(url)


async def test_the_figma_route_keeps_query_and_fragment_and_refuses_trailing_text(
    client: AsyncClient,
) -> None:
    slug, event_id = await _setup_event(client, slug="figma-whole-url")
    figma = f"{_photos_url(slug, event_id)}/figma"
    url = "https://www.figma.com/design/AbC123/Checkout?node-id=12-34&t=xyz#comments"

    stored = await client.post(figma, json={"url": f"  {url}  ", "title": "Checkout"})
    assert stored.status_code == 201, stored.text
    assert stored.json()["external_url"] == url

    refused = await client.post(
        figma,
        json={"url": "https://www.figma.com/file/abc123/Flow <img src=x>", "title": ""},
    )
    assert refused.status_code == 422, refused.text
