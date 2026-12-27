"""Photo storage drivers: ``LocalPhotoStorage`` and ``GCSPhotoStorage``.

``LocalPhotoStorage`` writes to ``settings.photo_local_dir`` and returns
``None`` from :meth:`PhotoStorage.public_url` so callers serve bytes via an
authenticated endpoint. ``GCSPhotoStorage`` writes to GCS and returns a V4
signed URL (or public URL when ``gcs_photo_public`` is true).

Operator drivers cache per backend name (:func:`storage_for`); org-owned
drivers cache per ``(organization, config fingerprint)``
(:func:`driver_for_config`). Blocking I/O runs in worker threads.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from tripl.config import settings
from tripl.core.google_service_account import pinned_service_account_info

if TYPE_CHECKING:
    from google.cloud.storage import Bucket, Client


class StoredObject(NamedTuple):
    """One blob as the orphan sweep sees it: its key and when it was written."""

    key: str
    written_at: datetime


class PhotoStorage(ABC):
    backend_name: str

    def list_objects(self, prefix: str) -> Iterator[StoredObject]:
        """Every object whose key starts with *prefix*, for the orphan sweep.

        Synchronous on purpose: the only caller is a worker task, which runs
        outside an event loop. A backend without a listing API leaves this
        unimplemented and the sweep skips it.
        """
        raise NotImplementedError(f"{self.backend_name} backend cannot list its objects")

    def delete_blocking(self, key: str) -> None:
        """:meth:`delete` for a caller with no event loop (the orphan sweep)."""
        raise NotImplementedError(f"{self.backend_name} backend has no blocking delete")

    @abstractmethod
    async def save(self, key: str, data: bytes, content_type: str) -> None: ...

    @abstractmethod
    async def delete(self, key: str) -> None: ...

    @abstractmethod
    async def read(self, key: str) -> bytes:
        """Return raw bytes. Used by the local-backend download endpoint."""

    @abstractmethod
    async def public_url(self, key: str, content_type: str) -> str | None:
        """Return a URL the client can fetch directly, or ``None``.

        ``None`` signals that the resource must be served through the
        authenticated API endpoint (used by the local backend).
        """


class LocalPhotoStorage(PhotoStorage):
    backend_name = "local"

    def __init__(self, root: str) -> None:
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: str) -> Path:
        # Reject any traversal — keys are generated server-side, but guard
        # anyway so a malformed row can't escape the storage root.
        path = (self._root / key).resolve()
        if self._root not in path.parents and path != self._root:
            raise ValueError(f"storage key escapes root: {key!r}")
        return path

    async def save(self, key: str, data: bytes, content_type: str) -> None:
        del content_type  # unused for local fs
        path = self._path_for(key)
        await asyncio.to_thread(self._write, path, data)

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    async def delete(self, key: str) -> None:
        path = self._path_for(key)
        await asyncio.to_thread(self._unlink, path)

    @staticmethod
    def _unlink(path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()

    def list_objects(self, prefix: str) -> Iterator[StoredObject]:
        # Only regular files, and only under the prefix: the root is an
        # operator-chosen directory and may hold things tripl did not write.
        top = self._path_for(prefix) if prefix else self._root
        if not top.is_dir():
            return
        for path in top.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                mtime = path.stat().st_mtime
            except FileNotFoundError:
                continue
            yield StoredObject(
                key=path.relative_to(self._root).as_posix(),
                written_at=datetime.fromtimestamp(mtime, tz=UTC),
            )

    def delete_blocking(self, key: str) -> None:
        self._unlink(self._path_for(key))

    async def read(self, key: str) -> bytes:
        path = self._path_for(key)
        return await asyncio.to_thread(path.read_bytes)

    async def public_url(self, key: str, content_type: str) -> str | None:
        del key, content_type
        return None


class GCSPhotoStorage(PhotoStorage):
    backend_name = "gcs"

    def __init__(
        self,
        *,
        bucket_name: str,
        credentials_path: str = "",
        credentials_info: dict[str, Any] | None = None,
        public: bool = False,
        signed_url_ttl_seconds: int = 3600,
    ) -> None:
        if not bucket_name:
            raise RuntimeError("photo_storage_backend=gcs requires GCS_PHOTO_BUCKET to be set")
        # Local import — google-cloud-storage is only needed when this backend
        # is active. Keeps the local-only path import-light.
        from google.cloud import storage as gcs

        if credentials_info is not None:
            # Org-owned bucket: use its own service account, never the server's
            # credential file or ambient identity.
            client = gcs.Client.from_service_account_info(credentials_info)
        elif credentials_path:
            client = gcs.Client.from_service_account_json(credentials_path)
        else:
            client = gcs.Client()
        self._client: Client = client
        self._bucket: Bucket = client.bucket(bucket_name)
        self._bucket_name = bucket_name
        self._public = public
        self._ttl = max(60, signed_url_ttl_seconds)

    async def save(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(self._upload, key, data, content_type)

    def _upload(self, key: str, data: bytes, content_type: str) -> None:
        blob = self._bucket.blob(key)
        blob.upload_from_string(data, content_type=content_type)
        if self._public:
            # Bucket may be configured uniform-bucket-level-access; ignore the
            # ACL call failure in that case — callers can mark the whole
            # bucket public instead.
            with contextlib.suppress(Exception):
                blob.make_public()

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._delete, key)

    def _delete(self, key: str) -> None:
        # Local import for the same reason as the client above: google-* is only
        # installed when this backend is active.
        from google.api_core import exceptions as gcs_exceptions

        blob = self._bucket.blob(key)
        try:
            blob.delete()
        except gcs_exceptions.NotFound:
            # Treat NotFound as a no-op because the object is already gone.
            # Propagate all other errors (permission, network, quota) so a
            # failed delete never reports success while the blob stays readable.
            return

    def list_objects(self, prefix: str) -> Iterator[StoredObject]:
        for blob in self._client.list_blobs(self._bucket, prefix=prefix):
            written_at = blob.time_created or blob.updated
            if written_at is None:
                # No timestamp means no age, and an object of unknown age is
                # never old enough to delete.
                continue
            yield StoredObject(key=blob.name, written_at=written_at)

    def delete_blocking(self, key: str) -> None:
        self._delete(key)

    async def read(self, key: str) -> bytes:
        # The GCS backend does not stream through our API by default — the
        # client uses signed URLs. Reading here is still useful for audit /
        # debug tooling, so the method is implemented.
        return await asyncio.to_thread(self._download, key)

    def _download(self, key: str) -> bytes:
        return self._bucket.blob(key).download_as_bytes()  # type: ignore[no-any-return]

    async def public_url(self, key: str, content_type: str) -> str | None:
        del content_type
        if self._public:
            return f"https://storage.googleapis.com/{self._bucket_name}/{key}"
        return await asyncio.to_thread(self._signed_url, key)

    def _signed_url(self, key: str) -> str:
        blob = self._bucket.blob(key)
        return blob.generate_signed_url(  # type: ignore[no-any-return]
            version="v4",
            expiration=timedelta(seconds=self._ttl),
            method="GET",
        )


_BY_NAME: dict[str, PhotoStorage] = {}


class UnknownPhotoBackend(RuntimeError):
    """A photo names a backend this process cannot build a driver for."""


def storage_for(backend: str) -> PhotoStorage:
    """Return the cached driver for a backend name (``local`` or ``gcs``).

    Reads must pass each row's recorded ``storage_backend``: after the instance
    setting changes, older keys exist only in the old store. Any other name raises
    :class:`UnknownPhotoBackend`. ``gcs`` raises other errors when its bucket or
    credentials are missing, so code serving photos must handle every error.
    """
    name = backend.lower().strip()
    cached = _BY_NAME.get(name)
    if cached is not None:
        return cached
    if name == "gcs":
        built: PhotoStorage = GCSPhotoStorage(
            bucket_name=settings.gcs_photo_bucket,
            credentials_path=settings.gcs_photo_credentials_path,
            public=settings.gcs_photo_public,
            signed_url_ttl_seconds=settings.gcs_photo_signed_url_ttl_seconds,
        )
    elif name == "local":
        built = LocalPhotoStorage(default_local_dir())
    else:
        raise UnknownPhotoBackend(
            f"Unknown photo storage backend {backend!r} (expected 'local' or 'gcs')"
        )
    _BY_NAME[name] = built
    return built


def get_photo_storage() -> PhotoStorage:
    """The driver new uploads are written to: whatever ``settings`` names now.

    Reads go through :func:`storage_for` with the row's own backend instead.
    Tests override ``photo_storage_backend`` and ``photo_local_dir`` and clear
    the cache with :func:`reset_photo_storage`.
    """
    backend = settings.photo_storage_backend.lower().strip()
    try:
        return storage_for(backend)
    except UnknownPhotoBackend as exc:
        # A misconfigured instance, not a stored row with an unknown name, so the
        # message names the setting.
        raise RuntimeError(
            f"Unknown photo_storage_backend={settings.photo_storage_backend!r} "
            "(expected 'local' or 'gcs')"
        ) from exc


def default_local_dir() -> str:
    return settings.photo_local_dir or str(Path.cwd() / "var" / "photos")


@dataclass(frozen=True)
class StorageConfig:
    """Photo driver settings for one scope.

    ``owner_org_id=None`` means operator storage (:func:`storage_for`).
    Otherwise it describes an org's own GCS bucket (with ``credentials_json``,
    never server credentials) or self-hosted operator local storage.
    """

    owner_org_id: uuid.UUID | None
    backend: str
    bucket: str = ""
    public: bool = False
    signed_url_ttl_seconds: int = 3600
    #: An organization's service-account JSON (decrypted); "" for the operator.
    credentials_json: str = ""

    def fingerprint(self) -> str:
        """A digest of every value the driver is built from: one per version."""
        material = json.dumps(
            {
                "backend": self.backend,
                "bucket": self.bucket,
                "public": self.public,
                "ttl": self.signed_url_ttl_seconds,
                "credentials": self.credentials_json,
            },
            sort_keys=True,
        )
        return hashlib.sha256(material.encode()).hexdigest()

    def store_identity(self) -> tuple[str, str]:
        """Which physical store the blobs are in: a bucket or the local root.

        Two configurations of the same bucket (say, before and after turning
        public URLs on) write into one store, and the orphan sweep has to see
        them as one: a key written under either is referenced in both.
        """
        if self.backend == "gcs":
            return ("gcs", self.bucket)
        return ("local", str(Path(default_local_dir()).resolve()))


def operator_storage_config() -> StorageConfig:
    """The operator's storage as this process runs it (startup-applied settings)."""
    return StorageConfig(
        owner_org_id=None,
        backend=settings.photo_storage_backend.lower().strip(),
        bucket=settings.gcs_photo_bucket,
        public=settings.gcs_photo_public,
        signed_url_ttl_seconds=settings.gcs_photo_signed_url_ttl_seconds,
    )


class MissingStorageCredentials(RuntimeError):
    """An organization's GCS storage has no service-account JSON of its own."""


_BY_CONFIG: dict[tuple[uuid.UUID, str], PhotoStorage] = {}


def driver_for_config(config: StorageConfig) -> PhotoStorage:
    """Return the cached driver for ``config``, keyed by ``(org, fingerprint)``.

    Operator configs delegate to :func:`storage_for`. Org-owned GCS configs
    require ``credentials_json`` and raise :class:`MissingStorageCredentials`
    rather than falling back to server or ambient credentials.
    """
    if config.owner_org_id is None:
        return storage_for(config.backend)
    cache_key = (config.owner_org_id, config.fingerprint())
    cached = _BY_CONFIG.get(cache_key)
    if cached is not None:
        return cached
    name = config.backend.lower().strip()
    if name == "gcs":
        if not config.credentials_json:
            raise MissingStorageCredentials(
                f"Organization {config.owner_org_id} storage names a GCS bucket without "
                "service-account credentials of its own"
            )
        built: PhotoStorage = GCSPhotoStorage(
            bucket_name=config.bucket,
            credentials_info=pinned_service_account_info(json.loads(config.credentials_json)),
            public=config.public,
            signed_url_ttl_seconds=config.signed_url_ttl_seconds,
        )
    elif name == "local":
        built = LocalPhotoStorage(default_local_dir())
    else:
        raise UnknownPhotoBackend(
            f"Unknown photo storage backend {config.backend!r} (expected 'local' or 'gcs')"
        )
    _BY_CONFIG[cache_key] = built
    return built


def reset_photo_storage() -> None:
    _BY_NAME.clear()
    _BY_CONFIG.clear()
