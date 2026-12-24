import { queryOptions } from '@tanstack/react-query'
import { sourceFreshnessApi } from '@/api/sourceFreshness'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { orgRoot } from '@/lib/activeOrg'

/** Every metrics-catalog cache in every project. */
export const metricsCatalogRootKey = () => [...orgRoot(), 'metrics-catalog'] as const

/** Every metrics-catalog list cache for a project (filters extend the key). */
export const metricsCatalogKey = (slug: string | undefined) =>
  [...metricsCatalogRootKey(), slug] as const

/** One filtered page of the metrics catalog. */
export const metricsCatalogListKey = (
  slug: string | undefined,
  status: string,
  kind: string,
  search: string,
  review = '',
) => [...metricsCatalogKey(slug), status, kind, search, review] as const

/** One catalog metric's definition — or, without `metricId`, all of them. */
export const metricDefinitionKey = (slug: string | undefined, metricId?: string) =>
  metricId === undefined
    ? ([...orgRoot(), 'metricDefinition', slug] as const)
    : ([...orgRoot(), 'metricDefinition', slug, metricId] as const)

/** The generated batch SQL of every metric in a project. */
export const metricGeneratedSqlKey = (slug: string | undefined) =>
  [...orgRoot(), 'metric-generated-sql', slug] as const

/** The generated batch SQL one metric's card shows. */
export const metricGeneratedSqlForMetricKey = (slug: string | undefined, metricId: string) =>
  [...metricGeneratedSqlKey(slug), metricId] as const

/**
 * The drilldown caches MonitoringDetailPage fills for one entity, by scope
 * (`event`, `event_type`, `project_total`, `metric`). The page extends each with
 * its range and filters; these prefixes are what a save, a collect or the
 * realtime layer invalidates.
 */
export const monitoringSeriesRootKey = () => [...orgRoot(), 'monitoringMetrics'] as const
export const projectMonitoringSeriesKey = (slug: string | undefined) =>
  [...monitoringSeriesRootKey(), slug] as const
/** Every series of one scope — a fact collect refreshes every dependent metric. */
export const monitoringSeriesScopeKey = (slug: string | undefined, scope: string) =>
  [...projectMonitoringSeriesKey(slug), scope] as const
export const monitoringSeriesKey = (slug: string | undefined, scope: string, scopeId: string) =>
  [...monitoringSeriesScopeKey(slug, scope), scopeId] as const
export const monitoringSeriesRangeKey = (
  slug: string | undefined,
  scope: string,
  scopeId: string,
  rangeDays: number,
) => [...monitoringSeriesKey(slug, scope, scopeId), rangeDays] as const

export const projectMonitoringBreakdownsKey = (slug: string | undefined) =>
  [...orgRoot(), 'eventMetricBreakdowns', slug] as const
export const monitoringBreakdownsKey = (slug: string | undefined, scope: string, scopeId: string) =>
  [...projectMonitoringBreakdownsKey(slug), scope, scopeId] as const
export const monitoringBreakdownsColumnKey = (
  slug: string | undefined,
  scope: string,
  scopeId: string,
  column: string,
  rangeDays: number,
) => [...monitoringBreakdownsKey(slug, scope, scopeId), column, rangeDays] as const

export const projectAppVersionSeriesKey = (slug: string | undefined) =>
  [...orgRoot(), 'appVersionSeries', slug] as const
export const appVersionSeriesKey = (slug: string | undefined, scope: string, scopeId: string) =>
  [...projectAppVersionSeriesKey(slug), scope, scopeId] as const
export const appVersionSeriesRangeKey = (
  slug: string | undefined,
  scope: string,
  scopeId: string,
  scanConfigId: string | null | undefined,
  rangeDays: number,
) => [...appVersionSeriesKey(slug, scope, scopeId), scanConfigId, rangeDays] as const

/** Chart annotations shown on one entity's drilldown. */
export const projectChartAnnotationsKey = (slug: string | undefined) =>
  [...orgRoot(), 'chartAnnotations', slug] as const
/** Every planned-event list of one project (F18), for invalidation. */
export const projectPlannedEventsKey = (slug: string | undefined) =>
  [...orgRoot(), 'plannedEvents', slug] as const
/** The project-wide Annotations page's unfiltered lists. */
export const allPlannedEventsKey = (slug: string | undefined) =>
  [...projectPlannedEventsKey(slug), 'all'] as const
/** Suggested recurring windows; under the planned-event root, so planning one refreshes it. */
export const plannedWindowSuggestionsKey = (slug: string | undefined) =>
  [...projectPlannedEventsKey(slug), 'suggestions'] as const
export const allChartAnnotationsKey = (slug: string | undefined) =>
  [...projectChartAnnotationsKey(slug), 'all'] as const
export const plannedEventsRangeKey = (
  slug: string | undefined,
  scope: string,
  scopeId: string,
  rangeDays: number,
) => [...projectPlannedEventsKey(slug), scope, scopeId, rangeDays] as const
export const chartAnnotationsKey = (slug: string | undefined, scope: string, scopeId: string) =>
  [...projectChartAnnotationsKey(slug), scope, scopeId] as const
export const chartAnnotationsRangeKey = (
  slug: string | undefined,
  scope: string,
  scopeId: string,
  rangeDays: number,
) => [...chartAnnotationsKey(slug, scope, scopeId), rangeDays] as const

/**
 * Prefixes of every drilldown cache one catalog metric fills: its series, its
 * breakdowns and its app-version series (MonitoringDetailPage keys them all
 * `[family, slug, 'metric', metricId, …]`). A save that redefines the metric
 * makes the backend delete what those hold, so they must be refetched rather
 * than served stale for the minute of `staleTime`.
 */
export const metricDrilldownKeys = (slug: string | undefined, metricId: string) =>
  [
    monitoringSeriesKey(slug, 'metric', metricId),
    monitoringBreakdownsKey(slug, 'metric', metricId),
    appVersionSeriesKey(slug, 'metric', metricId),
  ] as const

/**
 * Every events-tab dynamics cache for a project — `eventMetricsApi.getEventsMetrics`.
 * TabMetricsCard extends it with branch, filters and range; the realtime layer
 * invalidates this prefix because the card does not poll while the stream is
 * live, so a finished scan or collection would otherwise never reach the chart.
 */
export const eventsMetricsKey = (slug: string | undefined) => [...orgRoot(), 'eventsMetrics', slug] as const

// ---------------------------------------------------------------------------
// Alerting
// ---------------------------------------------------------------------------

/**
 * The alert inbox caches for a project: the grouped inbox list, one group's
 * deliveries, and the "has this project ever delivered" probe. The realtime
 * layer invalidates all three when a delivery lands.
 */
export const alertInboxKey = (slug: string | undefined) => [...orgRoot(), 'alertInbox', slug] as const
/** The top-bar bell's open-incident slice; under the inbox prefix, so every
 * inbox invalidation refreshes it too. */
export const topbarInboxKey = (slug: string | undefined) =>
  [...alertInboxKey(slug), 'topbar'] as const
/** The Home "Start here" slice: the newest open incidents it picks one from. */
export const startHereIncidentsKey = (slug: string | undefined) =>
  [...alertInboxKey(slug), 'start-here'] as const
export const alertInboxGroupKey = (slug: string | undefined) => [...orgRoot(), 'alertInboxGroup', slug] as const
export const alertDeliveriesAnyKey = (slug: string | undefined) =>
  [...orgRoot(), 'alertDeliveriesAny', slug] as const

/** One incident group, as the deep-linked (pinned) copy caches it. */
export const alertInboxGroupItemKey = (
  slug: string | undefined,
  correlationGroupId: string | undefined,
) =>
  [...alertInboxGroupKey(slug), correlationGroupId] as const

/** One page of the grouped inbox. `request` is what the server is asked, so two
 * filter states that ask the same question share one cache entry. */
export const alertInboxListKey = (slug: string | undefined, status: string, request: unknown) =>
  [...alertInboxKey(slug), status, request] as const

/** Every delivery-log cache for a project. */
export const alertDeliveriesKey = (slug: string | undefined) => [...orgRoot(), 'alertDeliveries', slug] as const

/** One filtered page of the delivery log. */
export const alertDeliveriesPageKey = (slug: string | undefined, filters: unknown, offset: number) =>
  [...alertDeliveriesKey(slug), filters, offset] as const

/** The deliveries one incident sent. */
export const incidentDeliveriesKey = (slug: string | undefined, correlationGroupId: string) =>
  [...alertDeliveriesKey(slug), 'incident', correlationGroupId] as const

/** One delivery, frozen payload included. */
export const alertDeliveryKey = (slug: string | undefined, deliveryId: string | null | undefined) =>
  [...orgRoot(), 'alertDelivery', slug, deliveryId] as const

export const alertDestinationsKey = (slug: string | undefined) =>
  [...orgRoot(), 'alertDestinations', slug] as const

export const monitorsSummaryKey = (slug: string | undefined) => [...orgRoot(), 'monitors-summary', slug] as const

/** One monitor, and its history. */
export const projectMonitorKey = (slug: string | undefined) => [...orgRoot(), 'monitor', slug] as const
export const monitorDetailKey = (slug: string | undefined, monitorId: string | undefined) =>
  [...projectMonitorKey(slug), monitorId] as const
export const projectMonitorHistoryKey = (slug: string | undefined) =>
  [...orgRoot(), 'monitor-history', slug] as const
export const monitorHistoryKey = (slug: string | undefined, monitorId: string | undefined) =>
  [...projectMonitorHistoryKey(slug), monitorId] as const

/** The top bar's bell. */
export const topbarNotificationsKey = (slug: string | null | undefined) =>
  [...orgRoot(), 'topbarNotifications', slug] as const
export const topbarDeliveriesKey = (slug: string | null | undefined) =>
  [...topbarNotificationsKey(slug), 'deliveries'] as const

/**
 * Active signals. One family for every surface — the Events tabs and rows, and
 * the expanded list the bell, Overview and Anomalies share —
 * so a single prefix refreshes them all.
 */
export const activeSignalsRootKey = () => [...orgRoot(), 'activeSignals'] as const
export const activeSignalsKey = (slug: string | undefined) =>
  [...activeSignalsRootKey(), slug] as const
export const expandedSignalsKey = (slug: string | undefined) =>
  [...activeSignalsKey(slug), 'expanded'] as const
export const eventsTabSignalsKey = (slug: string | undefined) =>
  [...activeSignalsKey(slug), 'tabs'] as const
export const eventRowSignalsKey = (slug: string | undefined, bucketIds: readonly string[]) =>
  [...activeSignalsKey(slug), 'rows', bucketIds.join(',')] as const
/** Anomalies row sparklines: a signals invalidation refreshes them too. */
export const signalSeriesKey = (slug: string | undefined, rowKeys: readonly string[]) =>
  [...activeSignalsKey(slug), 'series', rowKeys.join(',')] as const

/**
 * Verdict summary on the Anomalies page. Under `activeSignalsKey` on purpose:
 * every verdict write already invalidates that prefix, so the summary follows.
 */
export const signalVerdictSummaryKey = (slug: string | undefined, days: number) =>
  [...activeSignalsKey(slug), 'verdictSummary', days] as const

/** The events-tab dynamics chart under the table's filters and a live range. */
export const eventsMetricsChartKey = (
  slug: string | undefined,
  branchId: string | null,
  filters: {
    filterEtId: string | undefined
    debouncedSearch: string
    queryStatuses: readonly string[] | undefined
    filterTag: string
  },
  range: { from: string; to: string },
) =>
  [
    ...eventsMetricsKey(slug),
    branchId,
    filters.filterEtId,
    filters.debouncedSearch,
    filters.queryStatuses,
    filters.filterTag,
    range.from,
    range.to,
  ] as const

// ---------------------------------------------------------------------------
// Scans
// ---------------------------------------------------------------------------

export const scansKey = (slug: string | undefined) => [...orgRoot(), 'scans', slug] as const
export const scanConfigKey = (slug: string | undefined, scanConfigId: string | null | undefined) =>
  [...orgRoot(), 'scanConfig', slug, scanConfigId] as const

/** Scan jobs: every scan's, one scan's, and one scan's capped list. */
export const projectScanJobsKey = (slug: string | undefined) => [...orgRoot(), 'scanJobs', slug] as const
export const scanJobsKey = (slug: string | undefined, scanConfigId: string) =>
  [...projectScanJobsKey(slug), scanConfigId] as const
export const scanJobsLimitedKey = (slug: string | undefined, scanConfigId: string, limit: number) =>
  [...scanJobsKey(slug, scanConfigId), { limit }] as const

/**
 * `GET /scans/activity` (every scan's latest job, exact failing streak and 24h
 * rows). Under the `['scanJobs', slug]` prefix on purpose, so the stream's
 * scan-job invalidation reaches it; a mutation on ONE scan invalidates only
 * `scanJobsKey(slug, id)`, so it must invalidate this key too.
 */
export const scanActivityKey = (slug: string | undefined) =>
  [...projectScanJobsKey(slug), 'activity'] as const

/**
 * `GET /projects/{slug}/source-freshness` (F16, #269). Under the
 * `['scanJobs', slug]` prefix on purpose: freshness moves when a metrics
 * collection finishes, and the stream's scan-job invalidation already reaches
 * that prefix.
 */
export const sourceFreshnessKey = (slug: string | undefined) =>
  [...projectScanJobsKey(slug), 'sourceFreshness'] as const

/**
 * The one shape every freshness reader uses. Silent: freshness is a hint laid
 * over pages that have their own content, so a failed read renders nothing
 * rather than a toast about a chip.
 */
export const sourceFreshnessQueryOptions = (slug: string) =>
  queryOptions({
    queryKey: sourceFreshnessKey(slug),
    queryFn: ({ signal }) => sourceFreshnessApi.list(slug, signal),
    meta: SILENT_ERROR_META,
    staleTime: 60_000,
  })

export const platformPresenceKey = (slug: string | undefined, scanConfigId: string) =>
  [...orgRoot(), 'platformPresence', slug, scanConfigId] as const

/** The demo scenario's watchers on a scan run and a metric collection. */
export const demoScenarioScanWatchKey = (slug: string | undefined, scanJobId: string | undefined) =>
  [...orgRoot(), 'demo-scenario-scan-watch', slug, scanJobId] as const
export const demoScenarioCollectWatchKey = (
  slug: string | undefined,
  metricId: string | undefined,
  startedAt: number | undefined,
) => [...orgRoot(), 'demo-scenario-collect-watch', slug, metricId, startedAt] as const

// ---------------------------------------------------------------------------
// Metrics, fact tables and monitoring
// ---------------------------------------------------------------------------

export const factTablesKey = (slug: string | undefined) => [...orgRoot(), 'fact-tables', slug] as const
export const projectFactTableKey = (slug: string | undefined) => [...orgRoot(), 'fact-table', slug] as const
export const factTableKey = (slug: string | undefined, factTableId: string | null | undefined) =>
  [...projectFactTableKey(slug), factTableId] as const

export const projectAppVersionAdoptionKey = (slug: string | undefined) =>
  [...orgRoot(), 'appVersionAdoption', slug] as const
export const appVersionAdoptionKey = (
  slug: string | undefined,
  scanConfigId: string | null | undefined,
  rangeDays: number,
) => [...projectAppVersionAdoptionKey(slug), scanConfigId, rangeDays] as const

export const projectTopMoversKey = (slug: string | undefined) => [...orgRoot(), 'topMovers', slug] as const
export const topMoversKey = (
  slug: string | undefined,
  scanConfigId: string | null | undefined,
  scopeType: string,
  scopeRef: string,
  bucket: string | null | undefined,
  limit: number,
) => [...projectTopMoversKey(slug), scanConfigId, scopeType, scopeRef, bucket, limit] as const

export const projectBreakdownTimelineKey = (slug: string | undefined) =>
  [...orgRoot(), 'breakdownTimeline', slug] as const
/** Keyed on the range LENGTH, not the live bounds: those step every five
 * minutes, and a key that moved with them refetched the timeline each time. */
export const breakdownTimelineKey = (
  slug: string | undefined,
  scanConfigId: string | null | undefined,
  scopeType: string,
  scopeRef: string,
  breakdownColumn: string,
  breakdownValue: string,
  isOther: boolean,
  rangeDays: number | undefined,
) =>
  [
    ...projectBreakdownTimelineKey(slug),
    scanConfigId,
    scopeType,
    scopeRef,
    breakdownColumn,
    breakdownValue,
    isOther,
    rangeDays,
  ] as const

export const projectSeasonalityKey = (slug: string | undefined) => [...orgRoot(), 'seasonality', slug] as const
export const seasonalityKey = (
  slug: string | undefined,
  scanConfigId: string | null | undefined,
  scopeType: string,
  scopeRef: string,
  rangeDays: number,
) => [...projectSeasonalityKey(slug), scanConfigId, scopeType, scopeRef, rangeDays] as const

export const projectReleaseRegressionsKey = (slug: string | undefined) =>
  [...orgRoot(), 'releaseRegressions', slug] as const
export const releaseRegressionsKey = (slug: string | undefined, scanConfigId: string | null | undefined) =>
  [...projectReleaseRegressionsKey(slug), scanConfigId] as const

export const distributionDriftsRootKey = () => [...orgRoot(), 'distributionDrifts'] as const
export const projectDistributionDriftsKey = (slug: string | undefined) =>
  [...distributionDriftsRootKey(), slug] as const
export const distributionDriftsKey = (slug: string | undefined, scope: unknown, rangeDays: number) =>
  [...projectDistributionDriftsKey(slug), scope, rangeDays] as const

export const anomalyScopeOverridesKey = (slug: string | undefined) =>
  [...orgRoot(), 'anomalyScopeOverrides', slug] as const
export const projectAnomalySettingsKey = (slug: string | undefined) =>
  [...orgRoot(), 'projectAnomalySettings', slug] as const
/** The fixed list of countries a holiday calendar can use. */
export const holidayCountriesKey = (slug: string | undefined) =>
  [...orgRoot(), 'holidayCountries', slug] as const

/** The Overview page. Keyed kind-first, so the root covers every project's. */
export const overviewRootKey = () => [...orgRoot(), 'overview'] as const
/** Every window of one project's Overview volume chart. */
export const overviewVolumeRootKey = (slug: string | undefined) =>
  [...overviewRootKey(), 'volume', slug] as const
export const overviewVolumeKey = (slug: string | undefined, windowDays: number) =>
  [...overviewVolumeRootKey(slug), windowDays] as const
export const overviewTopEventsKey = (slug: string | undefined) =>
  [...overviewRootKey(), 'top-events', slug] as const
/** Home's "Mine" block: what the reader owns or watches, one key per list. */
export const overviewMineKey = (
  slug: string | undefined,
  userId: string | undefined,
  part: 'owned-events' | 'watched-events' | 'watched-event-types',
) => [...overviewRootKey(), 'mine', slug, userId, part] as const
export const overviewKpiSeriesKey = (slug: string | undefined) =>
  [...overviewRootKey(), 'kpi-series', slug] as const

/** Reconciliation. Keyed kind-first like the Overview. */
export const reconciliationRootKey = () => [...orgRoot(), 'reconciliation'] as const
export const reconciliationCoverageKey = (slug: string | undefined, days: number) =>
  [...reconciliationRootKey(), 'coverage', slug, days] as const
export const projectDeadEventsKey = (slug: string | undefined) =>
  [...reconciliationRootKey(), 'dead', slug] as const
export const deadEventsKey = (slug: string | undefined, days: number) =>
  [...projectDeadEventsKey(slug), days] as const
export const projectShadowEventsKey = (slug: string | undefined) =>
  [...reconciliationRootKey(), 'shadow', slug] as const
export const shadowEventsKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  status: string,
) => [...projectShadowEventsKey(slug), branchId, status] as const
/** A shadow-events list read a page at a time by offset. */
export const shadowEventsPagesKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  status: string,
  search = '',
) => [...shadowEventsKey(slug, branchId, status), 'pages', search] as const
/** Home's preview of the newest undocumented events: one short page. */
export const shadowEventsPreviewKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  limit: number,
) => [...shadowEventsKey(slug, branchId, 'new'), 'preview', limit] as const

export const anomalyDryRunKey = (slug: string | undefined, jobId: string | null | undefined) =>
  [...orgRoot(), 'anomalyDryRun', slug, jobId] as const
export const anomalyDryRunSignalsKey = (
  slug: string | undefined,
  jobId: string | null | undefined,
  filters: Record<string, string>,
) => [...orgRoot(), 'anomalyDryRunSignals', slug, jobId, filters] as const
