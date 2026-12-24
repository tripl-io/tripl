import { useMemo, useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { eventCommentsApi } from '@/api/eventComments'
import { eventMetricsApi } from '@/api/eventMetrics'
import { eventsApi } from '@/api/events'
import { eventTypesApi } from '@/api/eventTypes'
import { metaFieldsApi } from '@/api/metaFields'
import { metricsCatalogApi } from '@/api/metricsCatalog'
import { scansApi } from '@/api/scans'
import { variablesApi } from '@/api/variables'
import { isNotFoundError } from '@/components/states'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import {
  adaptMetricSeries,
  defaultDrilldownGranularity,
  granularityForInterval,
  metricRollupMode,
} from '@/lib/metricAdapters'
import { formatMetricValue, metricAxisFormatter } from '@/lib/metricFormat'
import { aggregateMetricPoints, clampGranularityToRange, type MetricsGranularity } from '@/lib/metrics'
import type { MonitoringScope } from '@/lib/monitoring'
import {
  eventCommentsKey,
  eventHistoryKey,
  eventKey,
  eventsRootKey,
  eventTypesKey,
  metaFieldsKey,
  metricDefinitionKey,
  monitoringSeriesRangeKey,
  scanConfigKey,
  variablesKey,
} from '@/lib/queryKeys'
import { isHoldingSignals } from '@/lib/sourceFreshness'
import { useEventPropertyIds } from '@/pages/events/useEventPropertyIds'
import type { EventMetricsResponse, EventType, FieldDefinition, MetaFieldDefinition } from '@/types'
import { signalIncidentId } from '../../anomalies/signalTriage'
import type { DistributionScope } from '../DistributionTab'
import { partialWindow } from '../partialBuckets'
import { useChartAnnotations } from '../useChartAnnotations'
import { useMetricCollect } from '../useMetricCollect'
import type {
  MonitoringDetailSearch,
  MonitoringDetailSearchActions,
  MonitoringDetailTab,
} from '../useMonitoringDetailSearch'

// Stable empty reference so `metaFieldsQuery.data ?? EMPTY_META_FIELDS`
// doesn't mint a new array each render and bust the memoized lookup map.
const EMPTY_META_FIELDS: MetaFieldDefinition[] = []

export interface MonitoringDetailDataParams {
  slug: string | undefined
  scope: MonitoringScope
  scopeId: string
  branchId: string | null
  search: MonitoringDetailSearch
  searchActions: MonitoringDetailSearchActions
  timeRange: { from: string; to: string }
  refetchInterval: number | false
}

export function useMonitoringDetailData({
  slug,
  scope,
  scopeId,
  branchId,
  search,
  searchActions,
  timeRange,
  refetchInterval,
}: MonitoringDetailDataParams) {
  const { rangeDays } = search
  const isEventScope = scope === 'event'
  const isMetricScope = scope === 'metric'

  const eventQuery = useQuery({
    queryKey: eventKey(slug, branchId, scopeId),
    queryFn: () => eventsApi.get(slug!, scopeId, branchId),
    enabled: scope === 'event' && !!slug && !!scopeId,
    meta: SILENT_ERROR_META,
  })
  // The event's property list, for the drift list's type changes (F23); the
  // grid below reads the same cached query.
  const eventPropertyIds = useEventPropertyIds(slug, branchId, scope === 'event' ? scopeId : undefined)
  const event = eventQuery.data

  const historyQuery = useQuery({
    queryKey: eventHistoryKey(slug, branchId, scopeId),
    queryFn: () => eventsApi.history(slug!, scopeId, branchId),
    enabled: scope === 'event' && !!slug && !!scopeId,
    meta: SILENT_ERROR_META,
  })

  // Only the event and event-type pages read event types (the type's fields,
  // name and colour); a metric or project-total page used to download every
  // type with its field definitions, and blank itself if that failed.
  const eventTypesQuery = useQuery({
    queryKey: eventTypesKey(slug, branchId),
    queryFn: () => eventTypesApi.list(slug!, branchId),
    enabled: !!slug && (scope === 'event' || scope === 'event_type'),
    meta: SILENT_ERROR_META,
  })
  const eventTypes = eventTypesQuery.data

  // Secondary: a failure only costs the meta-field labels, and the global
  // toast says so — it is not a reason to blank the page.
  const metaFieldsQuery = useQuery({
    queryKey: metaFieldsKey(slug, branchId),
    queryFn: () => metaFieldsApi.list(slug!, branchId),
    enabled: scope === 'event' && !!slug,
  })
  const metaFields = metaFieldsQuery.data ?? EMPTY_META_FIELDS

  // Secondary as well: the properties grid resolves the field values' `${…}`
  // tokens with them, the same way the edit page does (and from the same
  // cache), so both pages count the same properties the list is missing.
  const variablesQuery = useQuery({
    queryKey: variablesKey(slug, branchId),
    queryFn: () => variablesApi.list(slug!, branchId),
    enabled: scope === 'event' && !!slug,
    meta: SILENT_ERROR_META,
  })

  // Catalog metric definition (header / color / version-column) — only the
  // `metric` scope; the other scopes derive their title from event(-type) data.
  const metricDefinitionQuery = useQuery({
    queryKey: metricDefinitionKey(slug, scopeId),
    queryFn: () => metricsCatalogApi.get(slug!, scopeId),
    enabled: scope === 'metric' && !!slug && !!scopeId,
    meta: SILENT_ERROR_META,
  })
  const metricDefinition = metricDefinitionQuery.data
  // Owned here, not by the header's Collect button: that button unmounts when
  // the page swaps to its error state or canWrite flickers, and an in-progress
  // watch must outlive it.
  const metricCollect = useMetricCollect(scopeId)

  // Every catalog metric renders through the shared metric formatters, in the
  // chart ticks, the tooltip and the stat card alike: percent units store
  // fractions (0.08 for 8 %) and render ×100, currency units lead
  // ('$1,234', not '1,234 $'), and a sub-1 value keeps two significant digits
  // (a 0.004 s latency used to tick and tooltip as '0'). The
  // axis leaves a trailing unit off, where every tick would repeat it; the
  // tooltip spells it out. Event scopes keep the count rendering.
  const metricUnit = metricDefinition?.unit ?? null
  const metricValueFormatter = useMemo(
    () => (isMetricScope ? metricAxisFormatter(metricUnit) : undefined),
    [isMetricScope, metricUnit],
  )
  const metricTooltipFormatter = useMemo(
    () => (isMetricScope ? (value: number) => formatMetricValue(value, metricUnit) : undefined),
    [isMetricScope, metricUnit],
  )
  // One tooltip/aria label for every chart on this page: catalog metrics carry
  // their unit ('%', 'ms', …, falling back to 'value'); event scopes keep the
  // historical 'events'.
  const metricSeriesLabel = scope === 'metric' ? metricDefinition?.unit || 'value' : 'events'
  // Event volumes sum into a coarser bucket; a ratio, average or percentage
  // metric averages instead.
  const rollupMode = scope === 'metric' ? metricRollupMode(metricDefinition) : 'sum'
  // Until a metric's definition arrives its rollup is unknown: anything drawn
  // with the 'sum' fallback would show a ratio metric summed, then snap.
  const rollupPending = scope === 'metric' && metricDefinitionQuery.isPending

  const metricsQuery = useQuery({
    // Keyed on the range length, not the live bounds: the bound steps every five
    // minutes, and the query function reads the current window on each fetch.
    queryKey: monitoringSeriesRangeKey(slug, scope, scopeId, rangeDays),
    queryFn: () => {
      if (scope === 'metric') {
        return metricsCatalogApi.getSeries(slug!, scopeId, timeRange).then(adaptMetricSeries)
      }
      if (scope === 'project_total') {
        return eventMetricsApi.getProjectTotalMetrics(slug!, {
          scan_config_id: scopeId,
          ...timeRange,
        })
      }
      if (scope === 'event_type') {
        return eventMetricsApi.getEventTypeMetrics(slug!, scopeId, timeRange)
      }
      return eventMetricsApi.getEventMetrics(slug!, scopeId, timeRange)
    },
    enabled: !!slug && !!scopeId,
    refetchInterval,
    // Keep the previous range's series on screen while the new range loads so the
    // chart doesn't remount into a loading flash on range change.
    placeholderData: keepPreviousData,
    meta: SILENT_ERROR_META,
  })
  // A range change that fails has no data for its new key. The last series of
  // this scope still feeds the header and the signal, so the Signal card keeps
  // what was typed into it; only the chart area shows the failure.
  const seriesScope = `${slug}|${scope}|${scopeId}`
  const [heldSeries, setHeldSeries] = useState<{ scope: string; data: EventMetricsResponse } | null>(null)
  if (metricsQuery.data && !metricsQuery.isPlaceholderData && metricsQuery.data !== heldSeries?.data) {
    setHeldSeries({ scope: seriesScope, data: metricsQuery.data })
  }
  const metrics = metricsQuery.data
    ?? (heldSeries?.scope === seriesScope ? heldSeries.data : undefined)
  const chartError = metricsQuery.isLoadingError ? metricsQuery.error : undefined
  // One default rule for every scope: the range's readable default,
  // never finer than the collection interval. A manual pick wins and stays
  // sticky across range changes — but is bumped coarser when it would draw more
  // points than a chart can take over the new range.
  // The collection interval's own granularity is exempt from that cap, so a
  // 15 min series can still be read at 15 min with its band and forecast.
  const nativeGranularity = granularityForInterval(metrics?.interval)
  const defaultGranularity = defaultDrilldownGranularity(rangeDays, metrics?.interval)
  const granularity = clampGranularityToRange(
    search.granularity ?? defaultGranularity,
    rangeDays,
    nativeGranularity,
  )
  // A pick equal to the default stays out of the URL, like every other param.
  const setGranularity = (next: MetricsGranularity) =>
    searchActions.setGranularity(next, defaultGranularity)
  const scanConfigId = metrics?.scan_config_id ?? (scope === 'project_total' ? scopeId : null)

  // Secondary: without it the By version tab stays hidden, and the global toast
  // names the failure.
  const scanConfigQuery = useQuery({
    queryKey: scanConfigKey(slug, scanConfigId),
    queryFn: () => scansApi.get(slug!, scanConfigId!),
    enabled: scope !== 'metric' && !!slug && !!scanConfigId,
  })
  // The scan feeding this series is late or overdue (F16, #269): its drop
  // signals are held, so a fall on the chart may not carry a marker yet. Read
  // off the same scan config response, no extra request.
  const scanConfig = scanConfigQuery.data
  const heldScans =
    scope !== 'metric' && scanConfig?.freshness && isHoldingSignals(scanConfig.freshness)
      ? [{
          id: scanConfig.id,
          name: scanConfig.name,
          data_source_id: scanConfig.data_source_id,
          freshness: scanConfig.freshness,
        }]
      : []
  // Catalog metrics expose their version column on the definition; the other
  // scopes read it off the resolved scan config.
  const hasVersionColumn = scope === 'metric'
    ? Boolean(metricDefinition?.app_version_column)
    : Boolean(scanConfigQuery.data?.app_version_column)
  // Which tabs this scope actually renders a trigger for — kept in step with
  // the TabsList below. A URL can ask for any of them, so the fallback has to
  // cover every absent tab: a value with no trigger leaves an empty page.
  const availableTabs = useMemo<MonitoringDetailTab[]>(
    () => [
      'volume',
      ...(hasVersionColumn ? (['versions'] as const) : []),
      ...(scope !== 'metric' ? (['heatmap', 'distribution'] as const) : []),
      ...(scope === 'event' || scope === 'metric' ? (['breakdowns'] as const) : []),
    ],
    [hasVersionColumn, scope],
  )
  const selectedTab: MonitoringDetailTab = availableTabs.includes(search.tab) ? search.tab : 'volume'

  // The hero's "Discussion (n)" chip.
  // The thread's own query and cache key, so the count and the thread below
  // cannot disagree, and a posted comment updates both.
  const discussionQuery = useQuery({
    queryKey: eventCommentsKey(slug ?? '', scopeId),
    queryFn: () => eventCommentsApi.list(slug!, scopeId),
    enabled: scope === 'event' && !!slug && !!scopeId,
    meta: SILENT_ERROR_META,
  })

  // The Events list's bulk "Mark as verified", for this one event.
  const queryClient = useQueryClient()
  const markVerifiedMutation = useMutation({
    mutationFn: () => eventsApi.bulkUpdate(slug!, [scopeId], { reviewed: true }, branchId),
    onSuccess: () => {
      toast.success('Marked as verified')
      void queryClient.invalidateQueries({ queryKey: eventsRootKey() })
      void queryClient.invalidateQueries({ queryKey: eventKey(slug, branchId, scopeId) })
    },
  })

  const eventDistributionEventTypeId = event?.event_type_id ?? null
  const distributionScope = useMemo<DistributionScope | null>(() => {
    if (scope === 'project_total' && scopeId) {
      return { scope_type: 'project_total', scope_ref: scopeId, scan_config_id: scopeId }
    }
    if (scope === 'event_type' && scopeId) {
      return { scope_type: 'event_type', scope_ref: scopeId }
    }
    if (scope === 'event' && eventDistributionEventTypeId) {
      return { scope_type: 'event_type', scope_ref: eventDistributionEventTypeId }
    }
    return null
  }, [eventDistributionEventTypeId, scope, scopeId])

  const chartData = useMemo(
    () => aggregateMetricPoints(metrics?.data ?? [], granularity, rollupMode),
    [granularity, metrics?.data, rollupMode],
  )
  // Where the collected series ends: the newest bucket's start plus one
  // bucket. An annotation past it is parked on that bucket, and the form says
  // so.
  const dataEnd = useMemo(() => {
    const points = metrics?.data ?? []
    const last = points.at(-1)
    if (!last) return null
    const previous = points.at(-2)
    const lastTime = new Date(last.bucket).getTime()
    const span = previous ? Math.max(0, lastTime - new Date(previous.bucket).getTime()) : 0
    return new Date(lastTime + span).toISOString()
  }, [metrics?.data])
  const annotationsQuery = useChartAnnotations({ slug, scope, scopeId, rangeDays, timeRange })

  const eventType = (eventTypes ?? []).find((candidate: EventType) => (
    scope === 'event'
      ? candidate.id === event?.event_type_id
      : scope === 'event_type' && candidate.id === scopeId
  ))
  const fieldDefMap = useMemo(
    () => new Map(
      (eventType?.field_definitions ?? []).map((field: FieldDefinition) => [field.id, field]),
    ),
    [eventType?.field_definitions],
  )
  const metaFieldMap = useMemo(
    () => new Map(
      metaFields.map((metaField: MetaFieldDefinition) => [metaField.id, metaField]),
    ),
    [metaFields],
  )

  const partialBuckets = useMemo(
    () => partialWindow(metrics?.data ?? [], granularity, nativeGranularity),
    [granularity, metrics?.data, nativeGranularity],
  )

  // Only the queries that define the entity blank the page, and only when they
  // have nothing to show: a failed refetch keeps the page, and what is typed
  // into it, under a notice. The series never blanks it, except when a scan
  // total (which has no other definition) does not exist. A disabled query
  // never errors, so the list covers every scope.
  const entityQueries = [eventQuery, eventTypesQuery, metricDefinitionQuery, metricsQuery]
  const scanTotalMissing = scope === 'project_total' && !metrics && isNotFoundError(chartError)
  const failedEntityQuery = [eventQuery, eventTypesQuery, metricDefinitionQuery]
    .find(query => query.isLoadingError)
    ?? (scanTotalMissing ? metricsQuery : undefined)
  // Whether the Volume tab is on screen rather than a skeleton or an error —
  // the moment an annotation handed over from the Anomalies list can take focus.
  const detailReady = !failedEntityQuery
    && !(scope === 'metric' && metricDefinitionQuery.isPending)
    && !(scope === 'event_type' && eventTypesQuery.isPending)
    && !(isEventScope && !event)
  // The flagged bucket the Signal card is about: the scope's latest signal.
  const latestSignal = metrics?.latest_signal ?? null
  const latestSignalIncidentId = latestSignal ? signalIncidentId(latestSignal) : null
  const chartIsLoading = metricsQuery.isLoading
    // A metric's rollup depends on its definition; charting before it arrives
    // would draw a sum and then snap to a mean.
    || rollupPending
  const lateDataPending = metricsQuery.isLoading || historyQuery.isLoading || eventTypesQuery.isLoading

  return {
    isEventScope,
    eventQuery,
    eventPropertyIds,
    event,
    historyQuery,
    eventTypesQuery,
    variablesQuery,
    metricDefinitionQuery,
    metricDefinition,
    metricCollect,
    metricUnit,
    metricValueFormatter,
    metricTooltipFormatter,
    metricSeriesLabel,
    rollupMode,
    rollupPending,
    metricsQuery,
    metrics,
    chartError,
    nativeGranularity,
    granularity,
    setGranularity,
    scanConfigId,
    heldScans,
    hasVersionColumn,
    availableTabs,
    selectedTab,
    discussionQuery,
    markVerifiedMutation,
    distributionScope,
    chartData,
    dataEnd,
    annotationsQuery,
    eventType,
    fieldDefMap,
    metaFieldMap,
    partialBuckets,
    entityQueries,
    failedEntityQuery,
    detailReady,
    latestSignal,
    latestSignalIncidentId,
    chartIsLoading,
    lateDataPending,
  }
}
