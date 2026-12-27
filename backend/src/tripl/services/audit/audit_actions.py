"""Audit action vocabulary served by ``GET /audit/actions``.

``tests/test_metric_save_and_audit_contracts.py`` fails if any recorded action is
missing from this catalog. The frontend mirror
``frontend/src/pages/settings/auditActionCatalog.fixture.json`` (pinned by
``tests/test_prelaunch_plan_settings.py``) and ``auditSentences.ts`` must stay in
sync with every action added here.

``PROJECT_GROUPS`` lists actions recorded with a project. ``WORKSPACE_GROUPS``
lists actions recorded without a project, which a project-scoped query never
matches. ``*.<verb>`` families derive from their schema literals.
"""

from typing import get_args

from tripl.schemas.alerting import AlertInboxAction
from tripl.schemas.audit import AuditActionCatalog, AuditActionGroup
from tripl.schemas.drift_action import DriftAction
from tripl.schemas.plan_branch import BranchTransitionAction


def _family(prefix: str, literal: object) -> list[str]:
    return [f"{prefix}.{verb}" for verb in get_args(literal)]


PROJECT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Events",
        (
            "event.create",
            "event.bulk_create",
            "event.update",
            "event.bulk_update",
            "event.delete",
            "event.bulk_delete",
            "event.duplicate_dismiss",
            "plan.csv_import",
            "event_comment.create",
            "event_comment.delete",
            "event_comment.action",
            "event_photo.upload",
            "event_photo.figma_attach",
            "event_photo.reorder",
            "event_photo.delete",
            "event_photo.comment_create",
            "event_photo.comment_delete",
        ),
    ),
    (
        "Schema",
        (
            "event_type.create",
            "event_type.update",
            "event_type.delete",
            "event_type.add_owner",
            "event_type.remove_owner",
            "field.create",
            "field.update",
            "field.delete",
            "meta_field.create",
            "meta_field.update",
            "meta_field.delete",
            "relation.create",
            "relation.update",
            "relation.delete",
            *_family("schema_drift", DriftAction),
        ),
    ),
    (
        # A filter group label, so it says what the rest of the app calls these:
        # properties. ``variable`` is only the code's name for them.
        "Properties",
        (
            "variable.create",
            "variable.update",
            "variable.delete",
            "variable.bulk_update",
            "variable.bulk_delete",
            "variable.values_clear",
            "variable.override_set",
            "variable.override_delete",
            "variable.override_bulk_set",
            "variable.override_bulk_delete",
            "variable.drift_action",
            "variable.property_drift_action",
        ),
    ),
    (
        "Versioning",
        (
            "plan_revision.create",
            "plan_branch.create",
            "plan_branch.delete",
            *_family("plan_branch", BranchTransitionAction),
            "plan_branch.merge",
            "plan_branch.revert",
            "plan_branch.update_from_main",
            "plan_branch.transfer_out",
            "plan_branch.transfer_in",
            "plan_branch.add_reviewer",
            "plan_branch.remove_reviewer",
            "plan_branch.comment_create",
            "plan_branch.comment_delete",
            "plan_branch.resolution_save",
            "plan_branch.resolution_batch_save",
            "plan_branch.resolution_delete",
            "plan_branch.set_target_version",
            "plan_branch_settings.update",
        ),
    ),
    (
        "Scans & reconciliation",
        (
            "scan_config.create",
            "scan_config.update",
            "scan_config.delete",
            "scan_config.run",
            # Both run an org admin's draft SQL against a warehouse credential.
            "scan_config.preview",
            "scan_config.dry_run",
            "scan_config.metrics_replay",
            "scan_config.event_groups.apply",
            "scan_job.cancel",
            # Accepting a shadow candidate files ``event.create`` under Events, or
            # ``shadow_event.link`` here when the plan already had the event.
            "shadow_event.link",
            "shadow_event.dismiss",
        ),
    ),
    (
        "Metrics & fact tables",
        (
            "metric_definition.create",
            "metric_definition.update",
            "metric_definition.bulk_update",
            "metric_definition.delete",
            "metric_definition.collect",
            "fact_table.create",
            "fact_table.update",
            "fact_table.delete",
            # The SQL-executing previews: they store nothing but run an editor's
            # SQL against a warehouse credential.
            "fact_table.preview",
            "metric.preview",
            "metric.fact_preview",
            "metric.series_preview",
        ),
    ),
    (
        "Alerting",
        (
            "alert_destination.create",
            "alert_destination.update",
            "alert_destination.delete",
            "alert_destination.test",
            "alert_rule.create",
            "alert_rule.update",
            "alert_rule.delete",
            "alert_rule.mute",
            "alert_rule.unmute",
            "alert_delivery.retry",
            *_family("alert_inbox", AlertInboxAction),
            "alert_inbox.notify_owners",
            "anomaly_scope_override.delete",
            "anomaly_settings.update",
            "anomaly_settings.dry_run",
        ),
    ),
    (
        "Signals",
        (
            "signal.acknowledge",
            "signal.unacknowledge",
            "signal.mute",
            "signal.unmute",
            "signal.mark_expected",
            "signal.unmark_expected",
            "signal.verdict",
            "signal.clear_verdict",
            "signal.notify_owners",
        ),
    ),
    (
        "Docs",
        (
            # Organization notes are written through a project, so these carry
            # that project regardless of note scope.
            "doc.create",
            "doc.update",
            "doc.move",
            "doc.delete",
            "doc.folder_delete",
            "doc.restore",
            "doc.import",
            # Sharing changes (before/after, no content) and org owner/admin
            # break-glass reads of hidden notes.
            "doc.share_update",
            "doc.break_glass_read",
            # A note's stored translations: an AI run asked for, a hand edit or
            # a restore, a translation removed.
            "doc.translate",
            "doc.translation_edit",
            "doc.translation_restore",
            "doc.translation_delete",
        ),
    ),
    (
        "Project",
        (
            # ``project.delete`` is recorded after its subject is gone, so it has
            # no project: it is under Workspace.
            "project.create",
            "project.update",
            "project.reset",
            "project.member_add",
            "project.member_update",
            "project.member_remove",
            "project_tracker_config.update",
            # The link template "used in code" turns a file and line into a link with.
            "check_run_settings.update",
            "project.reset_anomalies",
            "project.reset_drifts",
            "project.retire_unused_variables",
            # The docs catalog's default languages for agents and people.
            "project.docs_languages",
            "chart_annotation.create",
            "chart_annotation.delete",
            # Windows in which anomalies are expected and not alerted.
            "planned_event.create",
            "planned_event.update",
            "planned_event.delete",
            # Carries a project only when the key is scoped to one.
            "api_key.create",
        ),
    ),
)

WORKSPACE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Workspace",
        (
            "data_source.create",
            "data_source.update",
            "data_source.delete",
            "user.invite",
            "user.invite_revoke",
            "user.invite_accept",
            # Legacy action retained so older audit rows stay filterable.
            "user.role_update",
            "user.password_reset_link",
            "api_key.revoke",
            "settings.update",
            # Legacy action retained so older audit rows stay filterable.
            "settings.ai_update",
            "project.delete",
        ),
    ),
    (
        # ``org.delete_complete`` is recorded at platform scope (no organization)
        # so no organization feed lists it.
        "Organization",
        (
            "org.create",
            "org.update",
            # Legacy action retained so older audit rows stay filterable.
            "org.rename",
            "org.delete_request",
            "org.delete_cancel",
            "org.delete_complete",
            "org.member_role_update",
            "org.member_remove",
            "org.transfer_ownership",
            "org.group.create",
            "org.group.update",
            "org.group.delete",
            "org.group.member_add",
            "org.group.member_remove",
        ),
    ),
    (
        # Audit exports, webhook settings, and Enterprise retention settings.
        "Audit log",
        (
            "org.audit_export",
            "org.audit_webhook.create",
            "org.audit_webhook.update",
            "org.audit_webhook.delete",
            "org.audit_webhook.rotate_secret",
            "org.audit_webhook.test",
            "org.audit_retention.update",
        ),
    ),
    (
        # Access control (Enterprise): custom project roles, a group's role in a
        # project, and team sync — the identity provider's groups mapped to the
        # organization's groups at each single sign-on (``apply`` is a sign-in
        # that changed someone's groups).
        "Access control",
        (
            "org.project_role.create",
            "org.project_role.update",
            "org.project_role.delete",
            "org.group_grant.create",
            "org.group_grant.update",
            "org.group_grant.delete",
            "org.team_sync.update",
            "org.team_sync.apply",
        ),
    ),
    (
        # Escalation (Enterprise): an organization's escalation policies and the
        # alert routes that pick one per incident across its projects.
        "Escalation",
        (
            "org.escalation_policy.create",
            "org.escalation_policy.update",
            "org.escalation_policy.delete",
            "org.alert_route.create",
            "org.alert_route.update",
            "org.alert_route.delete",
        ),
    ),
    (
        # Plan governance (Enterprise): an organization's plan policies, the rules
        # its projects' validation, merges and main edits are held to.
        "Plan governance",
        (
            "org.governance_policy.create",
            "org.governance_policy.update",
            "org.governance_policy.delete",
        ),
    ),
    (
        # Organization OIDC SSO settings, domains, and sign-in events.
        "Single sign-on",
        (
            "org.sso.update",
            "org.sso.domain_add",
            "org.sso.domain_verify",
            "org.sso.domain_remove",
            "user.sso_login",
            "user.sso_provision",
            "user.sso_link",
            # Sign in with Google, the instance's own client.
            "user.google_sign_in",
            # Sign in through the instance's OpenID Connect provider (OIDC_*).
            "user.oidc_sign_in",
        ),
    ),
    (
        # SCIM 2.0 provisioning. Owner actions carry the owner; IdP actions
        # carry no user and ``{"via": "scim", "token_prefix": ...}``. Admin-group
        # role changes record ``org.member_role_update`` with ``"via": "scim_admin_group"``.
        "Provisioning (SCIM)",
        (
            "org.scim.token_create",
            "org.scim.token_revoke",
            "org.scim.config_update",
            "org.scim.user_provision",
            "org.scim.user_link",
            "org.scim.user_update",
            "org.scim.user_deactivate",
            "org.scim.user_reactivate",
            "org.scim.group_create",
            "org.scim.group_update",
            "org.scim.group_delete",
        ),
    ),
    (
        # Platform console. Suspension and step-ins record in the target
        # organization so its owners see them; admin grants and licenses are
        # platform-scoped (no organization).
        "Platform",
        (
            "org.suspend",
            "org.unsuspend",
            "platform.step_in",
            "platform.step_in_end",
            "platform.admin_grant",
            "platform.admin_revoke",
            # The Enterprise license key saved or removed in Settings (platform scope).
            "platform.license_set",
            "platform.license_clear",
        ),
    ),
)


def action_catalog() -> AuditActionCatalog:
    return AuditActionCatalog(
        project=[
            AuditActionGroup(label=label, actions=list(actions))
            for label, actions in PROJECT_GROUPS
        ],
        workspace=[
            AuditActionGroup(label=label, actions=list(actions))
            for label, actions in WORKSPACE_GROUPS
        ],
    )


def all_actions() -> set[str]:
    return {
        action for _label, actions in (*PROJECT_GROUPS, *WORKSPACE_GROUPS) for action in actions
    }
