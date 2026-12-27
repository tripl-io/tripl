from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class PhotoStorageConfig(UUIDMixin, TimestampMixin, Base):
    """One version of an organization's own photo storage settings.

    ``EventPhoto.storage_config_id`` names the version a photo was written with. Never
    change an existing row, write a new version: older photos are read with it, and
    processes cache it by id. Credentials in ``value`` are encrypted with
    :mod:`tripl.crypto`. Photos in the operator's storage have a NULL
    ``storage_config_id`` and no row here.
    """

    __tablename__ = "photo_storage_configs"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "config_hash", name="uq_photo_storage_configs_org_hash"
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    config_hash: Mapped[str] = mapped_column(String(64))
    backend: Mapped[str] = mapped_column(String(20))
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
