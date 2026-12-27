from __future__ import annotations

import enum


def enum_text(value: object) -> str:
    """The stored text of an enum column value, whether it is read back as a member or a string."""
    return str(getattr(value, "value", value))


class FieldDefinitionType(enum.StrEnum):
    string = "string"
    number = "number"
    boolean = "boolean"
    json = "json"
    enum = "enum"
    url = "url"


class MetaFieldType(enum.StrEnum):
    string = "string"
    url = "url"
    boolean = "boolean"
    enum = "enum"
    date = "date"


class Sensitivity(enum.StrEnum):
    none = "none"
    pii = "pii"
    phi = "phi"
    financial = "financial"
    secret = "secret"


class SchemaDriftType(enum.StrEnum):
    new_field = "new_field"
    missing_field = "missing_field"
    type_changed = "type_changed"
    enum_violation = "enum_violation"
    required_null_violation = "required_null_violation"
    regex_violation = "regex_violation"
    range_violation = "range_violation"


class SchemaDriftStatus(enum.StrEnum):
    open = "open"
    accepted = "accepted"
    snoozed = "snoozed"
    false_positive = "false_positive"


class EventCommentStatus(enum.StrEnum):
    """Resolution state of a discussion thread on an event."""

    open = "open"
    resolved = "resolved"
    snoozed = "snoozed"


class AlertInboxStatus(enum.StrEnum):
    open = "open"
    acknowledged = "acknowledged"
    resolved = "resolved"
    muted = "muted"
    false_positive = "false_positive"


class ShadowEventStatus(enum.StrEnum):
    new = "new"
    accepted = "accepted"
    dismissed = "dismissed"


class EventPhotoKind(enum.StrEnum):
    photo = "photo"
    figma = "figma"


class EventPhotoStorageBackend(enum.StrEnum):
    local = "local"
    gcs = "gcs"


class ScanInterval(enum.StrEnum):
    m15 = "15m"
    h1 = "1h"
    h6 = "6h"
    d1 = "1d"
    w1 = "1w"


class MergeResolutionChoice(enum.StrEnum):
    ours = "ours"
    theirs = "theirs"


class MetricScopeType(enum.StrEnum):
    project_total = "project_total"
    event_type = "event_type"
    event = "event"
    schema = "schema"
    distribution = "distribution"
    release_regression = "release_regression"
    # User-defined catalog metric series.
    metric = "metric"
    # Observed variable values outside the documented list.
    variable_value_drift = "variable_value_drift"
    # Late or overdue scan source.
    source_freshness = "source_freshness"
    # Open lifecycle finding (sunset overdue or successor silent).
    lifecycle = "lifecycle"
    # Open property drift between an event's property list and scan observations.
    property_drift = "property_drift"


class MetricKind(enum.StrEnum):
    """How a metric produces its per-bucket values."""

    sql = "sql"
    event_composition = "event_composition"
    # Aggregation over a fact table.
    fact = "fact"


class MetricStatus(enum.StrEnum):
    """Lifecycle status of a catalog metric."""

    draft = "draft"
    active = "active"
    archived = "archived"


class MetricAggregation(enum.StrEnum):
    """Aggregation applied by a ``fact`` metric over a fact table column."""

    count = "count"  # type: ignore[assignment]  # StrEnum member shadows str.count
    sum = "sum"
    avg = "avg"
    min = "min"
    max = "max"
    count_distinct = "count_distinct"


class MetricComposition(enum.StrEnum):
    """How an ``event_composition`` or ``fact`` metric combines its series.

    ``event_composition`` supports ``single``, ``ratio``, and
    ``per_distinct_user``. ``fact`` supports ``single`` and ``ratio``.
    """

    single = "single"
    ratio = "ratio"
    per_distinct_user = "per_distinct_user"


class ChartAnnotationScopeType(enum.StrEnum):
    project_total = "project_total"
    event_type = "event_type"
    event = "event"
    metric = "metric"


class ChartAnnotationSource(enum.StrEnum):
    """Origin of a chart annotation.

    ``manual`` is created in the UI, ``api`` via an external client, and
    ``release`` automatically when an app version activates (rejected on API
    writes).
    """

    manual = "manual"
    release = "release"
    api = "api"


class AnomalyDirection(enum.StrEnum):
    spike = "spike"
    drop = "drop"


class SignalTriageAction(enum.StrEnum):
    """Triage action recorded on an open signal.

    ``acknowledged`` and the four verdicts apply to a single bucket; ``muted``
    silences the scope until ``muted_until`` (``None`` means until unmuted).
    """

    acknowledged = "acknowledged"
    muted = "muted"
    expected = "expected"
    tracking_bug = "tracking_bug"
    false_positive = "false_positive"
    real_issue = "real_issue"


class AnomalyDryRunStatus(enum.StrEnum):
    """Lifecycle status of an anomaly settings dry-run job.

    ``partial`` means the time budget ran out after scoring the busiest scopes;
    ``cancelled`` retains scopes scored before cancellation.
    """

    pending = "pending"
    running = "running"
    completed = "completed"
    partial = "partial"
    cancelled = "cancelled"
    failed = "failed"


# Values must match the verdict members of ``SignalTriageAction``.
class SignalVerdict(enum.StrEnum):
    """What an open signal turned out to be. A signal has at most one verdict."""

    expected = "expected"
    tracking_bug = "tracking_bug"
    false_positive = "false_positive"
    real_issue = "real_issue"


class SignalExpectedReason(enum.StrEnum):
    """Why an ``expected`` signal was expected. Documents only; it does not
    suppress later buckets."""

    campaign = "campaign"
    release = "release"
    seasonality = "seasonality"
    other = "other"


class MetricBreakdownAnomalyKind(enum.StrEnum):
    volume = "volume"
    parity = "parity"


class AlertDriftType(enum.StrEnum):
    new_field = "new_field"
    missing_field = "missing_field"
    type_changed = "type_changed"
    enum_violation = "enum_violation"
    required_null_violation = "required_null_violation"
    regex_violation = "regex_violation"
    range_violation = "range_violation"
    distribution_shift = "distribution_shift"
    missing = "missing"
    volume_drop = "volume_drop"
    # Written by the variable-value-drift candidate builder. A scope missing
    # from the native enum fails the delivery INSERT and takes the whole
    # collection transaction with it.
    value_drift = "value_drift"
    # Written by the source-freshness candidate builder: late source data or an
    # overdue scan schedule (prefixed to stay distinct on the shared column).
    source_late = "source_late"
    source_overdue = "source_overdue"
    # Written by the lifecycle candidate builder (matches ``LifecycleFindingKind``).
    sunset_overdue = "sunset_overdue"
    successor_silent = "successor_silent"
    # Written by the property-drift candidate builder (matches ``PropertyDriftKind``).
    # ``type_change`` is a property type change (distinct from schema ``type_changed``).
    new_property = "new_property"
    missing_required = "missing_required"
    type_change = "type_change"


class ReleaseRegressionKind(enum.StrEnum):
    missing = "missing"
    volume_drop = "volume_drop"


# Must stay in sync with ``REASON_*`` in ``tripl.core.analyzers.release_regression``.
class ReleaseComparabilityReason(enum.StrEnum):
    """Reason a release-regression check could or could not compare releases."""

    comparable = "comparable"
    no_baseline = "no_baseline"
    baseline_no_volume = "baseline_no_volume"
    population_mismatch = "population_mismatch"


class DistributionDriftBand(enum.StrEnum):
    stable = "stable"
    minor = "minor"
    significant = "significant"


class AlertRuleFilterField(enum.StrEnum):
    event_type = "event_type"
    event = "event"
    direction = "direction"
    # A catalog metric (MetricDefinition id). Only a ``metric``-scope signal
    # carries one; every other signal passes a metric filter through, the way a
    # project-total signal passes an ``event`` filter.
    metric = "metric"


class AlertRuleFilterOperator(enum.StrEnum):
    eq = "eq"
    ne = "ne"
    in_ = "in"
    not_in = "not_in"


class AlertMessageFormat(enum.StrEnum):
    plain = "plain"
    slack_mrkdwn = "slack_mrkdwn"
    telegram_html = "telegram_html"
    telegram_markdownv2 = "telegram_markdownv2"


class ProjectGenerationStatus(enum.StrEnum):
    """Provisioning lifecycle for demo projects.

    Regular projects start ``ready``. Demo projects transition from ``seeding``
    to ``ready`` or ``failed``, and stay hidden from normal lists until ready.
    """

    pending = "pending"
    seeding = "seeding"
    ready = "ready"
    failed = "failed"


class DemoHistoryStatus(enum.StrEnum):
    """Background history-fill status of a demo project.

    ``filling`` while older history is still being added to an open demo, then
    ``complete``, or ``failed`` if it stopped. A failed demo stays usable with partial
    history. A demo that needs no fill starts as ``complete``. Null for regular
    projects and for demos without a recorded fill.
    """

    filling = "filling"
    complete = "complete"
    failed = "failed"


class OrganizationRole(enum.StrEnum):
    """A member's role within an organization.

    ``owner`` and ``admin`` manage the organization and have implicit ``owner``
    access to every project; only an ``owner`` can assign or remove owners.
    ``member`` uses explicit project memberships or the default project role.
    """

    owner = "owner"
    admin = "admin"
    member = "member"


class OrganizationStatus(enum.StrEnum):
    """Lifecycle status of an organization.

    ``deleting``: every request to the organization returns 404 while it is purged.
    ``suspended``: members still see it listed, but its requests return 403 and
    scheduled jobs pause until it is unsuspended.
    """

    active = "active"
    deleting = "deleting"
    suspended = "suspended"


class ApiKeyScope(enum.StrEnum):
    """Permission scope of an API key.

    ``read`` allows reads only. ``write`` also allows changes that the user's role
    permits, except actions that require a browser session, such as managing members,
    invitations and API keys. ``check_upload`` allows reads and recording
    ``tripl check`` runs, and is always bound to one project.
    """

    read = "read"
    write = "write"
    check_upload = "check_upload"


class ProjectMemberRole(enum.StrEnum):
    """A member's role inside a project.

    Organization owners and admins have ``owner`` access to every project without a
    membership. Other members without a project membership get the organization's
    default project role. ``none`` means no access: the project returns 404. As the
    default role, it limits members to projects they were added to.
    """

    none = "none"
    editor = "editor"
    viewer = "viewer"
