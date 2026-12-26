"""Periodic housekeeping for storage-bound tables.

- prune SchemaDrift rows past their retention horizon. The drift table only
  re-upserts rows that still represent live drift, so anything older than
  ``core.drift_activity.DRIFT_RETENTION_DAYS`` no longer corresponds to anything
  the catalog should surface.
- redispatch AlertDelivery rows left `pending` with no job to send them. The send
  job is queued in the transaction that mints the row and retries itself, so
  only a job that ended without recording an outcome, or a suspended
  organization's rows, leave one behind.
- prune scan previews and dry runs (``scan_preview_jobs``,
  ``scan_dry_run_jobs``) after ``SCAN_PREVIEW_RETENTION_DAYS``: each is an
  answer the scan form polls for once, and nothing deleted them before.
- prune uploaded ``tripl check`` runs (``check_runs``) after
  ``CHECK_RUN_RETENTION_DAYS``, except the latest default-branch run of each
  repository, which "used in code" on an event shows until a newer one
  replaces it.
- delete photo blobs no ``event_photos`` row references. Inline deletion alone
  leaks them: an event, project or branch delete removes photo rows by FK
  cascade without a storage call, and two concurrent ``delete_photo`` calls can
  each see the other's row and both keep the blob.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from tripl.config import settings
from tripl.core.drift_activity import retention_cutoff
from tripl.jobs.catalog import (
    CLEANUP_CHECK_RUNS,
    CLEANUP_DISTRIBUTION_DRIFTS,
    CLEANUP_SCAN_JOBS,
    CLEANUP_SCHEMA_DRIFTS,
    REQUEUE_STRANDED_ALERT_DELIVERIES,
    SWEEP_ORPHAN_PHOTO_BLOBS,
)
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.models.alert_destination import AlertDestination
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.event_photo import EventPhoto
from tripl.models.organization import Organization
from tripl.models.photo_storage_config import PhotoStorageConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.models.schema_drift import SchemaDrift
from tripl.services.alerting.send_queue import (
    COMBINABLE_CHANNELS,
    MAX_DISPATCH_ATTEMPTS,
    STRANDED_DELIVERY_MINUTES,
    queue_delivery,
    queue_digest,
    with_live_job,
)
from tripl.services.events.event_photo_service import PHOTO_KEY_PREFIX
from tripl.services.orgs.active_org_scope import in_active_org
from tripl.services.orgs.photo_storage_service import (
    group_org_stores,
    list_first,
    operator_photo_backends,
    operator_store_identity,
    org_key_prefix,
)
from tripl.services.plan import check_run_service
from tripl.storage import PhotoStorage, storage_for
from tripl.worker.registry import worker_task

logger = logging.getLogger(__name__)


@worker_task(CLEANUP_SCHEMA_DRIFTS)
def cleanup_schema_drifts() -> dict[str, object]:
    cutoff = retention_cutoff()
    session = _get_sync_session()
    try:
        result = session.execute(delete(SchemaDrift).where(SchemaDrift.detected_at < cutoff))
        session.commit()
        deleted = int(getattr(result, "rowcount", 0) or 0)
        logger.info("Pruned %d schema_drifts rows older than %s", deleted, cutoff.isoformat())
        return {"deleted": deleted, "cutoff": cutoff.isoformat()}
    finally:
        session.close()


@worker_task(CLEANUP_SCAN_JOBS)
def cleanup_scan_jobs() -> dict[str, object]:
    """Prune old terminal scan history while preserving every active job.

    Scan previews and dry runs go in the same pass, on their own shorter
    horizon (:func:`_prune_scan_previews`).
    """
    cutoff = datetime.now(UTC) - timedelta(days=settings.scan_job_retention_days)
    session = _get_sync_session()
    try:
        result = session.execute(
            delete(ScanJob).where(
                # A scan may run across the retention boundary. Prefer its
                # completion time; legacy rows lacking it use the last update,
                # then creation only if both timestamps are absent.
                func.coalesce(ScanJob.completed_at, ScanJob.updated_at, ScanJob.created_at)
                < cutoff,
                ScanJob.status.in_(
                    (
                        ScanJobStatus.completed.value,
                        ScanJobStatus.failed.value,
                        ScanJobStatus.cancelled.value,
                    )
                ),
            )
        )
        previews_deleted, dry_runs_deleted = _prune_scan_previews(session)
        session.commit()
        deleted = int(getattr(result, "rowcount", 0) or 0)
        logger.info(
            "Pruned %d scan_jobs rows older than %s, %d scan previews, %d scan dry runs",
            deleted,
            cutoff.isoformat(),
            previews_deleted,
            dry_runs_deleted,
        )
        return {
            "deleted": deleted,
            "cutoff": cutoff.isoformat(),
            "previews_deleted": previews_deleted,
            "dry_runs_deleted": dry_runs_deleted,
        }
    finally:
        session.close()


@worker_task(CLEANUP_CHECK_RUNS)
def cleanup_check_runs() -> dict[str, object]:
    """Delete uploaded check runs past retention; a repository's current run stays."""
    cutoff = datetime.now(UTC) - timedelta(days=settings.check_run_retention_days)
    session = _get_sync_session()
    try:
        deleted = check_run_service.prune_runs(session, cutoff)
        session.commit()
        logger.info("Pruned %d check_runs rows older than %s", deleted, cutoff.isoformat())
        return {"deleted": deleted, "cutoff": cutoff.isoformat()}
    finally:
        session.close()


def _prune_scan_previews(session: Session) -> tuple[int, int]:
    """Delete scan previews and dry runs past ``SCAN_PREVIEW_RETENTION_DAYS``.

    The detector settings dry runs (``AnomalySettingsDryRunJob``) go on the same
    horizon; they are not counted in the returned pair, which names the two scan
    kinds.

    Both are one answer the scan form (or an API caller) polls for once: the
    result lives in the row's ``result_summary`` and nothing reads it after the
    poll that found it finished. Nothing deleted them before, so every Preview
    click a visitor made stayed in the database for the life of the project.

    Unlike the ``ScanJob`` cleanup above, an UNFINISHED row is pruned too once it has
    not moved for the whole window. A preview runs one warehouse query bounded
    by its timeout, so one still ``pending`` or ``running`` days later is a row
    whose worker died, not a job in flight. Age is measured the same way as a
    scan's: completion first, then the last update, then creation.
    """
    cutoff = datetime.now(UTC) - timedelta(days=settings.scan_preview_retention_days)
    counts: list[int] = []
    for model in (ScanPreviewJob, ScanDryRunJob):
        result = session.execute(
            delete(model).where(
                func.coalesce(model.completed_at, model.updated_at, model.created_at) < cutoff
            )
        )
        counts.append(int(getattr(result, "rowcount", 0) or 0))
    session.execute(
        delete(AnomalySettingsDryRunJob).where(
            func.coalesce(
                AnomalySettingsDryRunJob.completed_at,
                AnomalySettingsDryRunJob.updated_at,
                AnomalySettingsDryRunJob.created_at,
            )
            < cutoff
        )
    )
    return counts[0], counts[1]


@worker_task(CLEANUP_DISTRIBUTION_DRIFTS)
def cleanup_distribution_drifts() -> dict[str, object]:
    """Keep significant drift longer than stable and minor observations."""
    now = datetime.now(UTC)
    significant_cutoff = now - timedelta(days=settings.distribution_drift_retention_days)
    minor_cutoff = now - timedelta(days=settings.distribution_drift_minor_retention_days)
    session = _get_sync_session()
    try:
        significant = session.execute(
            delete(DistributionDrift).where(
                DistributionDrift.band == "significant",
                DistributionDrift.bucket < significant_cutoff,
            )
        )
        minor = session.execute(
            delete(DistributionDrift).where(
                DistributionDrift.band.in_(("stable", "minor")),
                DistributionDrift.bucket < minor_cutoff,
            )
        )
        session.commit()
        significant_deleted = int(getattr(significant, "rowcount", 0) or 0)
        minor_deleted = int(getattr(minor, "rowcount", 0) or 0)
        deleted = significant_deleted + minor_deleted
        logger.info("Pruned %d distribution_drifts rows", deleted)
        return {
            "deleted": deleted,
            "significant_deleted": significant_deleted,
            "minor_deleted": minor_deleted,
        }
    finally:
        session.close()


@worker_task(REQUEUE_STRANDED_ALERT_DELIVERIES)
def requeue_stranded_alert_deliveries() -> dict[str, object]:
    """Redispatch `pending` deliveries no job is going to send.

    A job can end without recording an outcome: its final commit failed, it hit
    the hard time limit, or the supervisor gave up on its lost leases. Each
    redispatch spends one of ``MAX_DISPATCH_ATTEMPTS``; a row that has none left
    is marked failed so it stops cycling. A suspended organization's rows wait,
    spending nothing, until it is active again.
    """
    cutoff = datetime.now(UTC) - timedelta(minutes=STRANDED_DELIVERY_MINUTES)
    session = _get_sync_session()
    try:
        # Rows of a disabled destination are selected too: the send task refuses
        # them with a `failed` row that names the toggle, while a filter here
        # would leave them `pending` for good.
        pending = session.execute(
            select(AlertDelivery, AlertDestination.type)
            .join(AlertDestination, AlertDelivery.destination_id == AlertDestination.id)
            .where(
                AlertDelivery.status == AlertDeliveryStatus.pending.value,
                AlertDelivery.created_at < cutoff,
                AlertDelivery.updated_at < cutoff,
                in_active_org(AlertDelivery.project_id),
            )
        ).all()
        live = with_live_job(session, [delivery for delivery, _type in pending])
        requeued = exhausted = 0
        # One flush's members share a destination and a transaction timestamp;
        # they go back out as the one message they were minted for.
        digests: dict[tuple[uuid.UUID, datetime], list[uuid.UUID]] = {}
        for delivery, destination_type in pending:
            if delivery.id in live:
                continue
            if delivery.dispatch_attempts >= MAX_DISPATCH_ATTEMPTS:
                delivery.status = AlertDeliveryStatus.failed.value
                # A row that waited out a retry already carries its real cause.
                if delivery.error_message is None:
                    delivery.error_message = (
                        f"Stranded in pending: exhausted {MAX_DISPATCH_ATTEMPTS} "
                        "redispatch attempts without delivery."
                    )
                exhausted += 1
                continue
            delivery.dispatch_attempts += 1
            requeued += 1
            if destination_type in COMBINABLE_CHANNELS and (delivery.payload_snapshot or {}).get(
                "digest"
            ):
                digests.setdefault((delivery.destination_id, delivery.created_at), []).append(
                    delivery.id
                )
            else:
                queue_delivery(session, delivery.id)
        for (destination_id, created_at), delivery_ids in digests.items():
            queue_digest(
                session, delivery_ids, destination_id=destination_id, created_at=created_at
            )
        session.commit()
        logger.info(
            "Reaper: re-enqueued %d stranded alert deliveries, marked %d exhausted (older than %s)",
            requeued,
            exhausted,
            cutoff.isoformat(),
        )
        return {"requeued": requeued, "exhausted": exhausted, "cutoff": cutoff.isoformat()}
    finally:
        session.close()


@dataclass
class _SweptStore:
    """One physical store the sweep lists, and only under the prefixes tripl wrote.

    ``owner`` ``None`` is the operator's store: its legacy ``events/`` prefix
    plus every organization's ``orgs/{id}/events/`` (an organization without
    storage of its own writes there). An organization's own store is listed
    only under its own prefix, with its own credentials (F20 PR11): ``builds``
    holds one driver per version of that store, newest first, and the first
    that can list is used (an older version's key is often revoked).
    """

    label: str
    owner: uuid.UUID | None
    builds: list[Callable[[], PhotoStorage]]
    prefixes: set[str] = field(default_factory=set)
    backend: str = ""
    version_ids: frozenset[uuid.UUID] = frozenset()


def _stores_to_sweep(session: Session) -> list[_SweptStore]:
    """Every store a photo row can point at, keyed by (owner, bucket or root)."""
    org_ids = list(session.scalars(select(Organization.id)).all())
    stores: list[_SweptStore] = []
    operator_identities: set[tuple[str, str]] = set()
    for backend in operator_photo_backends():
        operator_identities.add(operator_store_identity(backend))
        stores.append(
            _SweptStore(
                label=backend,
                owner=None,
                builds=[partial(storage_for, backend)],
                prefixes={PHOTO_KEY_PREFIX, *(org_key_prefix(org_id) for org_id in org_ids)},
                backend=backend,
            )
        )
    rows = session.scalars(
        select(PhotoStorageConfig).order_by(PhotoStorageConfig.created_at.desc())
    ).all()
    # The operator's own store (a self-hosted organization on the local backend)
    # is already listed under every organization's prefix.
    for org_store in group_org_stores(rows, skip=operator_identities):
        stores.append(
            _SweptStore(
                label=f"org:{org_store.org_id}:{org_store.backend}",
                owner=org_store.org_id,
                builds=org_store.builders(),
                prefixes={org_key_prefix(org_store.org_id)},
                version_ids=org_store.version_ids,
            )
        )
    return stores


def _store_has_rows(session: Session, store: _SweptStore) -> bool:
    """Whether any photo row points at this store at all (the empty-database guard)."""
    stmt = select(func.count()).select_from(EventPhoto).where(EventPhoto.storage_key.is_not(None))
    if store.owner is None:
        stmt = stmt.where(
            EventPhoto.storage_config_id.is_(None), EventPhoto.storage_backend == store.backend
        )
    else:
        stmt = stmt.where(EventPhoto.storage_config_id.in_(store.version_ids))
    return bool(session.scalar(stmt))


@worker_task(SWEEP_ORPHAN_PHOTO_BLOBS)
def sweep_orphan_photo_blobs() -> dict[str, object]:
    """Delete photo blobs no ``event_photos`` row references, once they are old.

    Inline deletion cannot be the whole story: deleting an
    event, a project or a branch removes photo rows by FK cascade and never
    calls storage, and two concurrent ``delete_photo`` calls on the last two
    rows holding one key each see the other and both keep the blob. This sweep
    is the backstop that makes every such leak temporary.

    The grace period covers uploads in flight: ``upload_photo`` writes the
    blob BEFORE it commits the row, and a blob younger than
    ``photo_orphan_sweep_grace_hours`` is never touched. Each candidate is also
    re-checked against the table right before it is deleted, so a row
    committed while the listing ran still keeps its blob.

    Known limit: the grace is measured from the blob's write time, not from its
    last reference. A branch creation copies ``storage_key`` onto new rows
    inside a transaction this session cannot see; if the last committed row
    holding an OLD key is deleted while that transaction is still open, the
    sweep sees no reference and may delete the blob the copy is about to
    commit. The window is the length of one ``create_branch`` transaction.

    Per store and prefix (F20 PR11): the operator's store under ``events/`` and
    every organization's ``orgs/{id}/events/``; each organization's own
    storage, with its own credentials, under its own prefix only — never a
    prefix tripl did not write, because a bucket or directory may hold objects
    that are not tripl's. A key any row holds keeps its blob, in any project,
    on any branch and in any store — the same rule as
    ``event_photo_service._blob_is_referenced``, only broader. A store without
    a listing API is skipped and logged, and so is one no row points at.
    """
    cutoff = datetime.now(UTC) - timedelta(hours=settings.photo_orphan_sweep_grace_hours)
    session = _get_sync_session()
    deleted: list[str] = []
    skipped: list[str] = []
    try:
        referenced: set[str] | None = None
        for store in _stores_to_sweep(session):
            try:
                storage, objects = list_first(store.builds, store.prefixes)
                listed = [obj for obj in objects if obj.written_at < cutoff]
            except Exception:
                logger.exception(
                    "Cannot list the %s photo store; orphan sweep skips it", store.label
                )
                skipped.append(store.label)
                continue
            if not listed:
                continue
            if not _store_has_rows(session, store):
                # Old blobs and not one row pointing at this store is what an
                # empty or half-restored database looks like, not a set of
                # orphans. Deleting here would wipe every photo, so the sweep
                # refuses and says so; a real "no photos left" state costs only
                # the disk the leftovers use.
                logger.warning(
                    "Orphan photo sweep skipped %s: %d old blob(s) but no event_photos row "
                    "references this store",
                    store.label,
                    len(listed),
                )
                skipped.append(store.label)
                continue
            if referenced is None:
                referenced = {
                    key
                    for key in session.execute(
                        select(EventPhoto.storage_key).where(EventPhoto.storage_key.is_not(None))
                    )
                    .scalars()
                    .all()
                    if key
                }
            for obj in listed:
                if obj.key in referenced:
                    continue
                # Re-read, not trusted from the set above: a row committed
                # since then — a branch copy, a merge — owns the blob now.
                still_referenced = session.scalar(
                    select(func.count())
                    .select_from(EventPhoto)
                    .where(EventPhoto.storage_key == obj.key)
                )
                if still_referenced:
                    continue
                try:
                    storage.delete_blocking(obj.key)
                except Exception:
                    logger.exception(
                        "Failed to delete orphan photo blob %s:%s", store.label, obj.key
                    )
                    continue
                deleted.append(f"{store.label}:{obj.key}")
        logger.info("Swept %d orphan photo blob(s) older than %s", len(deleted), cutoff.isoformat())
        return {"deleted": deleted, "skipped_backends": skipped, "cutoff": cutoff.isoformat()}
    finally:
        session.close()
