from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin

# Well-known setting keys. Service-wide settings share the ``service`` document so
# the API can return and edit every section together. ``ai`` is a legacy operator
# document that is still read. An update removes the changed AI fields from it, or
# a reset field would return to its legacy value.
SERVICE_SETTINGS_KEY = "service"
AI_SETTINGS_KEY = "ai"
#: Organization issue-tracker defaults (organization scope only).
TRACKER_DEFAULTS_KEY = "tracker_defaults"

_OPERATOR_SCOPE = text("organization_id IS NULL")
_ORGANIZATION_SCOPE = text("organization_id IS NOT NULL")


class AppSetting(UUIDMixin, TimestampMixin, Base):
    """Runtime settings overrides: only overridden fields, one document per key and scope.

    The rest fall back from organization to operator (NULL ``organization_id``) to
    env, but a credential group never mixes scopes. Always filter by scope: ``key``
    alone matches every organization's row. Secrets use :mod:`tripl.crypto`.
    """

    __tablename__ = "app_settings"
    __table_args__ = (
        Index(
            "uq_app_settings_operator_key",
            "key",
            unique=True,
            postgresql_where=_OPERATOR_SCOPE,
            sqlite_where=_OPERATOR_SCOPE,
        ),
        Index(
            "uq_app_settings_organization_key",
            "organization_id",
            "key",
            unique=True,
            postgresql_where=_ORGANIZATION_SCOPE,
            sqlite_where=_ORGANIZATION_SCOPE,
        ),
    )

    key: Mapped[str] = mapped_column(String(100))
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, default=None
    )
