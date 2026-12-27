"""Extension points for separately installed packages.

Community runs with no extensions. A package declares an :class:`Extension`
instance (not the class) in the ``tripl.extensions`` entry point group. ORM model
modules are module paths in a separate group, ``tripl.models``: they are imported
while ``tripl.models`` initialises, too early to come from a hook.

Hooks cover routers, error formats, access gates, project access, lifecycle,
audit, demos, tenancy, stored secrets, plan policies and the worker, and default
to a no-op. They run in load order, sorted by entry point name. An access gate
refuses by raising :class:`GateRefused`, and the first refusal wins.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException, status

if TYPE_CHECKING:
    import uuid

    from fastapi import APIRouter, FastAPI, Request
    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession
    from starlette.responses import Response

    from tripl.context import OrgRef
    from tripl.core.plan_policy import PlanPolicyContext, PolicyViolation
    from tripl.crypto import SecretCipher
    from tripl.jobs.schedules import ScheduleEntry
    from tripl.models.audit_log import AuditLog
    from tripl.models.domain_enums import OrganizationRole
    from tripl.models.project import Project
    from tripl.models.user import User
    from tripl.services.settings.stored_secrets import SecretSlot
    from tripl.tenancy import TenancyPolicy

logger = logging.getLogger(__name__)

EXTENSION_GROUP = "tripl.extensions"
MODEL_GROUP = "tripl.models"

ErrorKind = Literal["http", "validation", "too_large"]


class GateRefused(HTTPException):
    """An extension's access gate refusing a request.

    Answered as JSON ``{"detail": ..., **extra}`` with ``status_code``, so an
    extension can tell the client how to get through (a sign-in URL, say).
    """

    def __init__(
        self,
        detail: str,
        *,
        extra: Mapping[str, Any] | None = None,
        status_code: int = status.HTTP_403_FORBIDDEN,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.extra: dict[str, Any] = dict(extra or {})


@dataclass(frozen=True)
class ExtensionRouter:
    """A router an extension mounts under ``/api/v1``.

    ``protected`` routes get the API's authentication and project-membership
    dependencies; ``outbound`` names, for the public-demo refusal, what a write
    on the router would send out of the instance (None when it sends nothing).
    """

    router: APIRouter
    protected: bool = True
    outbound: str | None = None


class Extension:
    """Base class for extensions: every hook is a no-op."""

    name = "extension"

    # -- routes and app --------------------------------------------------
    def api_routers(self) -> Sequence[ExtensionRouter]:
        """Routers mounted under ``/api/v1``, ahead of the core's."""
        return ()

    def install_app(self, app: FastAPI) -> None:
        """Anything else on the app: routers outside ``/api/v1``, exception handlers."""

    def error_response(
        self,
        path: str,
        kind: ErrorKind,
        status_code: int,
        detail: str,
        headers: Mapping[str, str] | None = None,
    ) -> Response | None:
        """An error on ``path`` in the extension's own format, or None for the default."""
        return None

    # -- access gates ----------------------------------------------------
    async def org_session_gate(
        self,
        request: Request,
        session: AsyncSession,
        user: User,
        org: OrgRef,
        *,
        role: OrganizationRole | None = None,
    ) -> None:
        """Refuse (raise :class:`GateRefused`) a browser session acting in ``org``."""

    async def api_key_use_gate(
        self,
        request: Request,
        session: AsyncSession,
        user: User,
        org_id: uuid.UUID,
        api_key: object,
    ) -> None:
        """Refuse an API key used in ``org_id``."""

    async def api_key_mint_gate(self, session: AsyncSession, org: OrgRef) -> None:
        """Refuse minting an API key in ``org`` from a session that is not tied to it."""

    # -- project access --------------------------------------------------
    def project_grants(self) -> Select[*tuple[Any, ...]] | None:
        """Return a SELECT of exactly ``(org_id, project_id, user_id, role)``, or ``None``.

        A row counts only when ``org_id`` is the project's own organization, the
        user is a member of it, and ``role`` is ``"editor"`` or ``"viewer"``
        (never ``"owner"``). Other rows are ignored. The higher of the grant and
        the user's own role wins, so a grant can open a hidden project but never
        lower a role. Runs while a query is built: keep it cheap and free of I/O.
        """
        return None

    async def project_permission_check(
        self,
        session: AsyncSession,
        user: User,
        project_id: uuid.UUID,
        permission: str,
    ) -> bool | None:
        """Check whether project editor ``user`` may use ``permission``.

        Called only for project editors (never org owners/admins or viewers).
        ``False`` refuses the write with 403; ``True`` or ``None`` defers to
        core. ``permission`` is one of ``project_permissions.PERMISSION_KEYS``.
        """
        return None

    async def project_permission_check_many(
        self,
        session: AsyncSession,
        user: User,
        project_ids: Sequence[uuid.UUID],
        permission: str,
    ) -> Mapping[uuid.UUID, bool | None]:
        """Batch form of :meth:`project_permission_check` for project lists.

        Override to answer for many projects in one query. Return ``False`` for
        each refused project; ``True``, ``None``, or an omitted key defers to
        core. The default calls :meth:`project_permission_check` per project.
        """
        return {
            project_id: await self.project_permission_check(session, user, project_id, permission)
            for project_id in project_ids
        }

    # -- lifecycle -------------------------------------------------------
    async def on_member_removed(
        self, session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, *, by_admin: bool
    ) -> Mapping[str, int]:
        """A member is leaving ``org_id``; returns counts of what was cleaned up, for audit."""
        return {}

    async def on_owner_demoted(
        self, session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        """``user_id`` stopped being an owner of ``org_id``."""

    async def on_membership_restored(
        self, session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        """``user_id`` joined ``org_id`` again through an invitation."""

    async def on_org_deleting(self, session: AsyncSession, org_id: uuid.UUID) -> None:
        """``org_id`` is being deleted: drop the extension's rows, before its groups go."""

    async def on_group_change(
        self,
        session: AsyncSession,
        org_id: uuid.UUID,
        group_id: uuid.UUID,
        *,
        added: Sequence[uuid.UUID] = (),
        removed: Sequence[uuid.UUID] = (),
    ) -> None:
        """Members were added to or removed from an organization group."""

    # -- audit -----------------------------------------------------------
    async def on_audit_recorded(
        self, session: AsyncSession, entry: AuditLog, org_id: uuid.UUID
    ) -> None:
        """An organization's audit row was added, in the writing transaction."""

    # -- demos -----------------------------------------------------------
    async def claim_ready_demo(
        self,
        session: AsyncSession,
        *,
        visitor_id: uuid.UUID,
        organization_id: uuid.UUID,
        name: str,
    ) -> Project | None:
        """A demo seeded ahead of time, moved to ``visitor_id`` in ``organization_id``.

        In the caller's transaction, no commit. ``None``: the visitor's demo is
        seeded now, as without the extension.
        """
        return None

    async def on_ready_demo_claimed(self) -> None:
        """A ready demo was handed out and committed (refill what is left)."""

    # -- tenancy ---------------------------------------------------------
    def tenancy(self) -> TenancyPolicy | None:
        """A multi-tenant service's policy (``tripl.tenancy``); ``None``: one team."""
        return None

    # -- stored secrets --------------------------------------------------
    def secret_cipher(self) -> SecretCipher | None:
        """The cipher for every stored secret (``tripl.crypto``); ``None``: the default.

        Asked once per process, at the first secret encrypted or decrypted (or
        the startup check), so return the same object each time.
        """
        return None

    def stored_secret_slots(self) -> Sequence[SecretSlot]:
        """Every encrypted value in the extension's own tables.

        ``services.settings.stored_secrets`` re-encrypts only listed slots: after
        a key rotation an omitted one is unreadable once the old key is gone.
        """
        return ()

    # -- plan policies ---------------------------------------------------
    async def plan_policy_violations(
        self, session: AsyncSession, context: PlanPolicyContext
    ) -> Sequence[PolicyViolation]:
        """Rules ``context`` breaks (``tripl.core.plan_policy``); none by default.

        Read-only: asked inside the caller's transaction, it must not write.
        """
        return ()

    # -- worker ----------------------------------------------------------
    def worker_task_modules(self) -> Sequence[str]:
        """Modules to import so their ``@worker_task`` handlers register."""
        return ()

    def worker_schedules(self) -> Sequence[ScheduleEntry]:
        """Periodic ``ScheduleEntry`` rows to reconcile into ``worker_schedules``."""
        return ()


_loaded: list[Extension] | None = None


def _load() -> list[Extension]:
    found: list[Extension] = []
    for point in sorted(entry_points(group=EXTENSION_GROUP), key=lambda p: p.name):
        found.append(point.load())
    for extension in found:
        if not isinstance(extension, Extension):
            raise TypeError(f"{extension!r} is not a tripl.extensions.Extension")
    if found:
        logger.info("extensions.loaded names=%s", ",".join(e.name for e in found))
    return found


def extensions() -> list[Extension]:
    """The installed extensions, loaded once."""
    global _loaded
    if _loaded is None:
        _loaded = _load()
    return _loaded


@contextmanager
def override_extensions(replacement: Sequence[Extension]) -> Iterator[None]:
    """Run with exactly ``replacement`` installed (tests)."""
    global _loaded
    previous = _loaded
    _loaded = list(replacement)
    try:
        yield
    finally:
        _loaded = previous


def import_model_modules() -> None:
    """Import every extension's ORM models, so ``Base.metadata`` has their tables."""
    for point in entry_points(group=MODEL_GROUP):
        importlib.import_module(point.value)


# -- dispatch helpers the core calls ---------------------------------------


async def org_session_gate(
    request: Request,
    session: AsyncSession,
    user: User,
    org: OrgRef,
    *,
    role: OrganizationRole | None = None,
) -> None:
    for extension in extensions():
        await extension.org_session_gate(request, session, user, org, role=role)


async def api_key_use_gate(
    request: Request, session: AsyncSession, user: User, org_id: uuid.UUID, api_key: object
) -> None:
    for extension in extensions():
        await extension.api_key_use_gate(request, session, user, org_id, api_key)


async def api_key_mint_gate(session: AsyncSession, org: OrgRef) -> None:
    for extension in extensions():
        await extension.api_key_mint_gate(session, org)


def project_grants() -> list[Select[*tuple[Any, ...]]]:
    """Every extension's project-grant SELECT (``Extension.project_grants``)."""
    found: list[Select[*tuple[Any, ...]]] = []
    for extension in extensions():
        grants = extension.project_grants()
        if grants is not None:
            found.append(grants)
    return found


async def project_permission_refused(
    session: AsyncSession, user: User, project_id: uuid.UUID, permission: str
) -> bool:
    """Whether any extension refuses ``permission`` to ``user`` in ``project_id``.

    Only a literal ``False`` refuses; an exception propagates, so a failing
    extension fails the request rather than letting it through.
    """
    for extension in extensions():
        verdict = await extension.project_permission_check(session, user, project_id, permission)
        if verdict is False:
            return True
    return False


async def project_permission_refused_many(
    session: AsyncSession,
    user: User,
    project_ids: Sequence[uuid.UUID],
    permission: str,
) -> set[uuid.UUID]:
    """Return the subset of ``project_ids`` where any extension refuses ``permission``.

    Calls :meth:`Extension.project_permission_check_many` once per extension
    that overrides a permission check, avoiding per-project queries in lists.
    """
    remaining = list(dict.fromkeys(project_ids))
    if not remaining:
        return set()
    refused: set[uuid.UUID] = set()
    for extension in extensions():
        if not remaining:
            break
        if (
            type(extension).project_permission_check_many is Extension.project_permission_check_many
            and type(extension).project_permission_check is Extension.project_permission_check
        ):
            continue
        verdicts = await extension.project_permission_check_many(
            session, user, remaining, permission
        )
        denied = {pid for pid in remaining if verdicts.get(pid) is False}
        if denied:
            refused.update(denied)
            remaining = [pid for pid in remaining if pid not in denied]
    return refused


async def on_member_removed(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, *, by_admin: bool
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for extension in extensions():
        counts.update(
            await extension.on_member_removed(session, org_id, user_id, by_admin=by_admin)
        )
    return counts


async def on_owner_demoted(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    for extension in extensions():
        await extension.on_owner_demoted(session, org_id, user_id)


async def on_membership_restored(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    for extension in extensions():
        await extension.on_membership_restored(session, org_id, user_id)


async def on_org_deleting(session: AsyncSession, org_id: uuid.UUID) -> None:
    for extension in extensions():
        await extension.on_org_deleting(session, org_id)


async def on_group_change(
    session: AsyncSession,
    org_id: uuid.UUID,
    group_id: uuid.UUID,
    *,
    added: Sequence[uuid.UUID] = (),
    removed: Sequence[uuid.UUID] = (),
) -> None:
    for extension in extensions():
        await extension.on_group_change(session, org_id, group_id, added=added, removed=removed)


async def on_audit_recorded(session: AsyncSession, entry: AuditLog, org_id: uuid.UUID) -> None:
    for extension in extensions():
        await extension.on_audit_recorded(session, entry, org_id)


async def claim_ready_demo(
    session: AsyncSession, *, visitor_id: uuid.UUID, organization_id: uuid.UUID, name: str
) -> tuple[Extension, Project] | None:
    """The first extension's ready demo for the visitor, and that extension."""
    for extension in extensions():
        project = await extension.claim_ready_demo(
            session, visitor_id=visitor_id, organization_id=organization_id, name=name
        )
        if project is not None:
            return extension, project
    return None


async def plan_policy_violations(
    session: AsyncSession, context: PlanPolicyContext
) -> list[PolicyViolation]:
    """Every extension's violations for ``context``, in load order."""
    found: list[PolicyViolation] = []
    for extension in extensions():
        found.extend(await extension.plan_policy_violations(session, context))
    return found


def error_response(
    path: str,
    kind: ErrorKind,
    status_code: int,
    detail: str,
    headers: Mapping[str, str] | None = None,
) -> Response | None:
    for extension in extensions():
        response = extension.error_response(path, kind, status_code, detail, headers)
        if response is not None:
            return response
    return None
