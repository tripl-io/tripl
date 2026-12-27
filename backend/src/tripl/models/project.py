from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import ProjectGenerationStatus
from tripl.models.enum_types import db_enum
from tripl.semver import DEFAULT_APP_VERSION_KEEP_RELEASES

if TYPE_CHECKING:
    from tripl.models.event_type import EventType
    from tripl.models.event_type_relation import EventTypeRelation
    from tripl.models.meta_field_definition import MetaFieldDefinition
    from tripl.models.variable import Variable


class Project(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        # Project slugs are unique within an organization.
        UniqueConstraint("organization_id", "slug", name="uq_projects_organization_slug"),
        # Target of composite ``(project_id, organization_id)`` FKs on
        # ``data_sources`` and ``api_keys``.
        UniqueConstraint("id", "organization_id", name="uq_projects_id_organization"),
    )

    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(255))
    # Owning organization. No ORM or server default so missing org context fails
    # on NOT NULL instead of falling back to the default organization.
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    description: Mapped[str] = mapped_column(Text, default="")
    # One retention policy for every app-version series in this project. The
    # source column remains per scan/metric, but the number of explicit releases
    # is a product-level choice and must not diverge between those sources.
    app_version_keep_releases: Mapped[int] = mapped_column(
        Integer,
        CheckConstraint(
            "app_version_keep_releases BETWEEN 1 AND 100",
            name="ck_projects_app_version_keep_releases_range",
        ),
        default=DEFAULT_APP_VERSION_KEEP_RELEASES,
        server_default=str(DEFAULT_APP_VERSION_KEEP_RELEASES),
        nullable=False,
    )
    # IANA zone name for this project's wall-clock schedules
    # (``AlertDestination.delivery_schedule_cron``) and the times in its alert messages.
    # Writes are checked by ``core.alert_schedule.validate_timezone``. An unresolvable
    # value falls back to UTC on read so that it cannot stop other projects' digests.
    timezone: Mapped[str] = mapped_column(
        String(64), default="UTC", server_default="UTC", nullable=False
    )
    # The docs catalog's default languages (lowercase BCP 47 tags): what an
    # agent reading a note without asking for a language gets, and what the
    # app opens notes in for people. NULL serves the original.
    docs_agent_lang: Mapped[str | None] = mapped_column(String(35), nullable=True, default=None)
    docs_human_lang: Mapped[str | None] = mapped_column(String(35), nullable=True, default=None)
    # How "used in code" on an event links a place a check run found to the
    # repository: a URL template with ``{repository_url}``, ``{repository}``,
    # ``{ref}``, ``{commit}``, ``{path}`` and ``{line}``. NULL shows the places
    # as plain text. Set through ``/check-run-settings``.
    code_url_template: Mapped[str | None] = mapped_column(String(2000), nullable=True, default=None)

    # ── Demo identity & provisioning lifecycle ─────────────────────────────
    # A demo is a first-class, generated project. Identity is this explicit
    # flag — never the slug, DataSource name, or host — so provisioning,
    # reset, cleanup, and runtime maintenance can target demos precisely.
    is_demo: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Which demo scenario recipe produced this workspace, so a reset or a
    # future migration can tell what shape to expect. NULL for real projects.
    # A seeding shell carries its creator's recipe; the worker that seeds it
    # restamps the recipe it actually ran when it promotes the demo to ready.
    demo_recipe_version: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    # Provisioning state. Real projects start ``ready``; demos go from ``seeding``
    # to ``ready`` or ``failed``. Project lists hide a demo until it is ready, but
    # ``GET /projects/{slug}`` still returns it so clients can poll the status.
    generation_status: Mapped[str] = mapped_column(
        db_enum(ProjectGenerationStatus, "project_generation_status"),
        default=ProjectGenerationStatus.ready.value,
        server_default=ProjectGenerationStatus.ready.value,
        nullable=False,
    )
    # Coarse label of the last provisioning step (progress hint). NULL when idle.
    generation_stage: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # Safe, user-facing failure summary when ``generation_status`` is ``failed``.
    # Never carries internals (stack traces, SQL, secrets).
    generation_error: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # Provenance: who created this project (demo self-service or otherwise). Lets
    # the creator manage their own demo without full owner rights. SET NULL so a
    # deleted user does not delete their projects.
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # When demo content last finished seeding — the anchor for retention and
    # runtime maintenance ticks. NULL until the first successful seed.
    demo_seeded_at: Mapped[datetime | None] = mapped_column(nullable=True, default=None)
    # The history fill that runs once a demo is ready (``DemoHistoryStatus``):
    # ``filling``, ``complete`` or ``failed``. NULL on a real project and on a
    # demo built before the fill existed.
    demo_history_status: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    # How many times the stall sweep re-queued a fill whose worker died
    # (``demo_status.stalled_fill_action``); it gives up after a few.
    demo_history_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # When the demo-runtime tick (``worker/tasks/metrics/tasks.py``) last advanced this demo's
    # synthetic clock. NULL until the first tick. Diagnostic/observability only —
    # the tick's correctness comes from the seeded series + DB unique constraints,
    # not this stamp.
    demo_last_tick_at: Mapped[datetime | None] = mapped_column(nullable=True, default=None)
    # Last explicit activity on this demo (a GET on the project, a reset/run). The
    # tick uses this to pause demos nobody is looking at (older than
    # ``DEMO_IDLE_PAUSE_MINUTES``) so inactive demos stop consuming worker time;
    # the next access resumes them. NULL falls back to ``demo_seeded_at``.
    demo_last_accessed_at: Mapped[datetime | None] = mapped_column(nullable=True, default=None)

    # Keep lazy (never ``lazy="selectin"``): plan reads use branch-scoped
    # queries, so eager loading would hydrate the entire plan on every slug
    # lookup. Retained for ORM delete cascades in ``purge_project_rows``
    # (``AsyncSession.delete`` loads them on demand).
    event_types: Mapped[list[EventType]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    meta_field_definitions: Mapped[list[MetaFieldDefinition]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    relations: Mapped[list[EventTypeRelation]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    variables: Mapped[list[Variable]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
