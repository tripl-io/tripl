"""The deep link an alert item carries, and the slugs it is built from.

``dispatch._create_delivery`` resolves ``app_base_url`` and ``org_slug`` once
per call, on the session it already holds, and hands them in: a settings read
here would check out a second connection per item while the digest flush holds
row locks. An unconfigured instance has ``app_base_url == ""`` and gets no
link. The link names the organization because a project slug is unique only
inside one.
"""

from __future__ import annotations

import uuid
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.models.project import Project
from tripl.services.projects.project_links import project_org_slugs_sync, project_url

# Query parameter naming the ONE item inside a delivery that a given message
# line was printed for. A query param rather than a fragment because that is the
# convention this frontend already uses for cross-page focus state — branch
# context, saved views, the events route state and the metrics catalog all ride
# ``useSearchParams``, and nothing in the app reads ``location.hash``.
ALERT_AUDIT_ITEM_PARAM = "item"

# Query parameter naming the INCIDENT the alert belongs to — the thing the page
# can act on. Same convention as above, and separate from ``item`` on purpose:
# the item picks the row a message line quoted, the incident picks the card that
# holds the actions, and one delivery can carry items from more than one.
ALERT_INCIDENT_PARAM = "incident"


def _alert_audit_item_anchor(scope_type: str, scope_ref: str) -> str:
    """Identity of one item within a delivery, as a URL query value.

    ``scope_ref`` alone is NOT an identity, even inside a single delivery: a
    release regression's scope_ref IS its event id, and one rule can carry both
    ``include_events`` and ``include_release_regressions``, so the event-scoped
    item and the regression arrive together holding the same ref. The pair
    ``(scope_type, scope_ref)`` is unique by construction — it is the key
    ``_prepare_alert_deliveries`` dedupes candidates on, and the partition
    cooldown is applied over.

    ``scope_type`` is a DB enum and can never contain ``:``, so the separator is
    unambiguous however free-form the ref gets; the value is percent-encoded
    because ``AlertDeliveryItem.scope_ref`` is a plain ``String(64)`` and the
    drift scopes key theirs on a field name.
    """
    return quote(f"{scope_type}:{scope_ref}", safe=":")


def _build_alert_audit_url(
    project_slug: str,
    delivery_id: uuid.UUID,
    *,
    org_slug: str,
    app_base_url: str,
    scope_type: str,
    scope_ref: str,
    correlation_group_id: uuid.UUID,
) -> str | None:
    """Deep link to the incident of one alert item, with the item's own row marked.

    Every scope links here: the incident card holds Ack / Resolve / Mute, and the
    delivery's row shows the numbers the message quoted. ``item`` is in the URL
    because one delivery packs several items, so the delivery id alone would make
    every line of a message open the same place.
    """
    if not app_base_url:
        return None
    anchor = _alert_audit_item_anchor(scope_type, scope_ref)
    # The incident id is derived (``dispatch._correlation_group_id``) and frozen
    # into this string: a migration that re-keys incidents has to rewrite
    # ``AlertDeliveryItem.details_path`` with the column, or sent links 404.
    return project_url(
        org_slug,
        project_slug,
        f"/alerting/{delivery_id}?{ALERT_AUDIT_ITEM_PARAM}={anchor}"
        f"&{ALERT_INCIDENT_PARAM}={correlation_group_id}",
        base_url=app_base_url,
    )


def _get_project_slug(session: Session, project_id: uuid.UUID) -> str:
    slug = session.execute(
        select(Project.slug).where(Project.id == project_id)
    ).scalar_one_or_none()
    if slug is None:
        msg = f"Project {project_id} not found"
        raise ValueError(msg)
    return slug


def _get_org_slug(session: Session, project_id: uuid.UUID) -> str:
    """The slug of the organization owning ``project_id``, for its deep links."""
    org_slug = project_org_slugs_sync(session, [project_id]).get(project_id)
    if org_slug is None:
        msg = f"Project {project_id} not found"
        raise ValueError(msg)
    return org_slug
