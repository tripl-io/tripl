import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { LineChart, Plus, X } from 'lucide-react'
import { toast } from 'sonner'
import { metricsCatalogApi } from '@/api/metricsCatalog'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { useScenarioArtifacts } from '@/demo/demoScenarioContext'
import { Panel } from '@/components/settings/kit'
import { FilterBar, FilterSearch, FilterSelect } from '@/components/ui/filter-bar'
import { SectionSkeleton } from '@/components/states'
import { useNow } from '@/hooks/useNow'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { formatNumber } from '@/lib/format'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { useCanWriteProject } from '@/lib/permissions'
import { countOf } from '@/lib/plural'
import { metricsCatalogListKey } from '@/lib/queryKeys'
import { getErrorMessage } from '@/lib/utils'
import {
  METRIC_KIND_LABEL,
  METRIC_STATUS_LABEL,
  METRIC_STATUSES,
  type MetricDefinitionListItem,
  type MetricDefinitionListResponse,
  type MetricStatus,
} from '@/types'
import {
  ANY_FILTER,
  KIND_FILTER_OPTIONS,
  REVIEW_FILTER_OPTIONS,
  STATUS_FILTER_OPTIONS,
  fetchWholeCatalog,
  hasActiveSignal,
  invalidateCatalog,
  isStaleMetric,
  restoreStatuses,
} from './catalog-parts/metricsCatalogHelpers'
import { MetricsCatalogStats } from './catalog-parts/MetricsCatalogStats'
import { MetricsCatalogTable } from './catalog-parts/MetricsCatalogTable'
import { useMetricsCatalogFilters } from './catalog-parts/useMetricsCatalogFilters'

/**
 * Metrics catalog body — the stat rollup, filters, and metric rows. Rendered as
 * the "Catalog" tab inside MetricsPage; owns its own data fetching and
 * spacing but not the page header/tab chrome (the parent provides those).
 */
export function MetricsCatalog({ slug }: { slug?: string }) {
  const qc = useQueryClient()
  // Reorder, bulk status and every row action are EditorUserDep; a viewer gets
  // the catalog to read and drill into, without controls that end in a 403.
  const canWrite = useCanWriteProject()
  const {
    kindFilter,
    statusFilter,
    reviewFilter,
    signalFilter,
    factTableFilter,
    factTableName,
    searchInput,
    search,
    selectedIds,
    setSelectedIds,
    toggleSelected,
    setServerFilter,
    changeSearch,
    toggleSignalFilter,
    clearFilters,
  } = useMetricsCatalogFilters(slug)

  const baseListKey = metricsCatalogListKey(slug, statusFilter, kindFilter, search, reviewFilter)
  // Under the same catalog prefix, so every write still invalidates it.
  const queryKey = factTableFilter ? [...baseListKey, { factTable: factTableFilter }] : baseListKey
  const metricsQuery = useQuery({
    queryKey,
    queryFn: () =>
      fetchWholeCatalog(slug!, {
        status: statusFilter ? [statusFilter] : undefined,
        kind: kindFilter || undefined,
        search: search || undefined,
        reviewed: reviewFilter ? reviewFilter === 'reviewed' : undefined,
        factTableId: factTableFilter || undefined,
      }),
    enabled: !!slug,
    staleTime: 30_000,
    // A new filter or search is a new cache entry. Without this every change
    // swapped the whole table for "Loading…" and the stats for "—", then
    // repainted, losing the scroll position on each pause in typing.
    // The previous rows stay, dimmed, until the new ones land.
    placeholderData: keepPreviousData,
  })
  const isRefreshing = metricsQuery.isPlaceholderData
  // The stat strip is a project-level summary, so it reads the UNFILTERED
  // catalog: counted from the filtered list, a search made the project look
  // like it had 0 metrics. With no filter on this is the same cache
  // entry as the list above, so it costs no second request.
  const summaryQuery = useQuery({
    queryKey: metricsCatalogListKey(slug, '', '', ''),
    queryFn: () => fetchWholeCatalog(slug!, {}),
    enabled: !!slug,
    staleTime: 30_000,
    meta: SILENT_ERROR_META,
  })
  const summary = summaryQuery.data
  const summaryItems = useMemo(() => summary?.items ?? [], [summary])

  const data = metricsQuery.data
  const metrics = useMemo(() => data?.items ?? [], [data])
  const total = data ? data.total : 0
  // More rows on the server than arrived: say so, and keep whole-catalog
  // actions (reorder) off, rather than acting on a slice.
  const isTruncated = !!data && metrics.length < total
  // Internal names of the loaded catalog — the collision set for the "Duplicate
  // as draft" copy-name suffixing.
  const existingNames = useMemo(() => new Set(metrics.map(m => m.name)), [metrics])
  // Server-side, so it sits on the same basis as the Metrics total beside it.
  // Counting the loaded page made the two stats disagree the moment the catalog
  // outgrew one page.
  const summaryTotal = summary ? summary.total : 0
  const active = summary?.active_total ?? summaryItems.filter(m => m.status === 'active').length
  // Staleness is judged against a clock that keeps moving. A "now" frozen at
  // mount never counted a metric that went stale while the tab stayed open —
  // the normal life of a monitoring surface. A fresh fetch moves it
  // too, so the count agrees with the rows it just received.
  const tickMs = useNow(60_000)
  const nowMs = Math.max(tickMs, metricsQuery.dataUpdatedAt)
  // Operational rollups over the whole catalog: no
  // filter — search, status, kind or the stat toggles themselves — changes them.
  const anomalyCount = useMemo(() => summaryItems.filter(hasActiveSignal).length, [summaryItems])
  const staleCount = useMemo(
    () => summaryItems.filter(m => isStaleMetric(m, nowMs)).length,
    [summaryItems, nowMs],
  )
  // Widest sparkline in the loaded set → the real "last N points" the Trend
  // column represents. Each spark is a trailing, bounded window
  // of metric-value buckets, so the point count is the honest, data-derived
  // label; the wall-clock window differs per metric interval and isn't knowable
  // at the column level.
  const trendPoints = useMemo(
    () => metrics.reduce((max, m) => Math.max(max, m.spark.length), 0),
    [metrics],
  )
  // Client-side view over the loaded list, applied on top of the server-side
  // status/kind/search filters.
  const visibleMetrics = useMemo(() => {
    if (signalFilter === 'anomalies') return metrics.filter(hasActiveSignal)
    if (signalFilter === 'stale') return metrics.filter(m => isStaleMetric(m, nowMs))
    return metrics
  }, [metrics, signalFilter, nowMs])
  // The coached demo scenario points at ONE row, not every row:
  // the collect step reads as an example ("pick a metric"), so N callouts would
  // be noise. Both ids are null outside a demo scenario, and the mark itself is
  // an early return, so nothing below changes for a real project.
  const scenarioMetricId = useScenarioArtifacts().metricId
  const coachTargetId = visibleMetrics[0]?.id ?? null
  // The debounced search counts too: for 250ms after "Clear" the list still
  // holds the old search's (empty) result, which is not "no metrics yet".
  const hasFilters =
    !!statusFilter
    || !!kindFilter
    || !!reviewFilter
    || !!factTableFilter
    || !!searchInput
    || !!search
    || !!signalFilter
  // Loaded with no metrics AND no active filters — the true "nothing here yet"
  // state, distinct from loading, error, and "filters matched nothing".
  const isEmpty = !metricsQuery.isError && !!data && metrics.length === 0 && !hasFilters

  // Reorder only makes sense against the full, unfiltered catalog: a partial
  // list can't express the canonical order the backend persists. Placeholder
  // rows belong to the previous filter, so they are not that list either.
  const canReorder =
    canWrite && !hasFilters && !isTruncated && !isRefreshing && metrics.length > 1

  // The active filters, named, for the "nothing matched" state.
  const activeFilterLabels = [
    searchInput ? `search “${searchInput}”` : null,
    statusFilter ? `status ${METRIC_STATUS_LABEL[statusFilter]}` : null,
    kindFilter ? `kind ${METRIC_KIND_LABEL[kindFilter]}` : null,
    reviewFilter === 'reviewed' ? 'reviewed metrics' : null,
    reviewFilter === 'unreviewed' ? 'metrics not yet reviewed' : null,
    factTableFilter ? `metrics reading ${factTableName}` : null,
    signalFilter === 'anomalies' ? 'metrics with anomalies' : null,
    signalFilter === 'stale' ? 'stale metrics' : null,
  ].filter((label): label is string => label !== null)

  const selected = useMemo(
    () => visibleMetrics.filter(m => selectedIds.has(m.id)),
    [visibleMetrics, selectedIds],
  )
  const allSelected = visibleMetrics.length > 0 && selected.length === visibleMetrics.length

  // From "some selected" the header box clears, as its minus sign promises;
  // only an empty selection selects everything.
  const toggleAll = () => {
    setSelectedIds(selected.length > 0 ? new Set() : new Set(visibleMetrics.map(m => m.id)))
  }

  const bulkStatusMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: async (status: MetricStatus) => {
      // Captured before the call: the Undo puts back what each row WAS.
      const previous = selected
        .filter(m => m.status !== status)
        .map(m => ({ id: m.id, status: m.status }))
      await metricsCatalogApi.bulkUpdate(slug!, {
        metric_ids: selected.map(m => m.id),
        status,
      })
      return { status, count: selected.length, previous }
    },
    onSuccess: ({ status, count, previous }) => {
      setSelectedIds(new Set())
      invalidateCatalog(qc, slug)
      // One click used to archive N metrics and stop their collection with no
      // way back. The toast carries the way back.
      toast.success(
        `${countOf(count, 'metric', 'metrics')} set to ${METRIC_STATUS_LABEL[status].toLowerCase()}.`,
        previous.length > 0 && slug
          ? {
              action: {
                label: 'Undo',
                onClick: () => {
                  restoreStatuses(slug, previous).then(
                    () => invalidateCatalog(qc, slug),
                    (error: unknown) => {
                      invalidateCatalog(qc, slug)
                      toast.error(`Could not undo — ${getErrorMessage(error)}`)
                    },
                  )
                },
              },
            }
          : undefined,
      )
    },
  })

  // Marks every selected metric reviewed in one call.
  const bulkReviewMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: async () => {
      await metricsCatalogApi.bulkUpdate(slug!, {
        metric_ids: selected.map(m => m.id),
        reviewed: true,
      })
      return selected.length
    },
    onSuccess: count => {
      setSelectedIds(new Set())
      invalidateCatalog(qc, slug)
      toast.success(`${countOf(count, 'metric', 'metrics')} marked reviewed.`)
    },
  })

  const reorderMut = useMutation({
    // Its own toast below; the rows snapping back needs a reason next to it.
    meta: SILENT_ERROR_META,
    mutationFn: (metricIds: string[]) =>
      metricsCatalogApi.reorder(slug!, { metric_ids: metricIds }),
    onMutate: async (metricIds: string[]) => {
      // Optimistic: repaint rows in the dropped order while the PATCH runs.
      await qc.cancelQueries({ queryKey })
      const previous = qc.getQueryData<MetricDefinitionListResponse>(queryKey)
      if (previous) {
        const byId = new Map(previous.items.map(item => [item.id, item]))
        qc.setQueryData<MetricDefinitionListResponse>(queryKey, {
          ...previous,
          items: metricIds
            .map(id => byId.get(id))
            .filter((item): item is MetricDefinitionListItem => item !== undefined),
        })
      }
      return { previous }
    },
    onError: (error, _ids, context) => {
      if (context?.previous) qc.setQueryData(queryKey, context.previous)
      // The rows jump back; without a word that looks like the drop misfired.
      toast.error(`Could not save the new order — ${getErrorMessage(error)}`)
    },
    onSettled: () => {
      invalidateCatalog(qc, slug)
    },
  })

  return (
    <div className={isEmpty ? 'flex min-h-[calc(100vh-14rem)] flex-col gap-6' : 'space-y-6'}>
      {metricsQuery.isError ? (
        <ErrorState
          title="Metrics unavailable"
          error={metricsQuery.error}
          onRetry={() => {
            void metricsQuery.refetch()
          }}
          compact
        />
      ) : isEmpty ? null : (
        <MetricsCatalogStats
          summary={summary}
          summaryTotal={summaryTotal}
          active={active}
          anomalyCount={anomalyCount}
          staleCount={staleCount}
          signalFilter={signalFilter}
          onToggleSignalFilter={toggleSignalFilter}
        />
      )}

      {!metricsQuery.isError &&
        (isEmpty ? (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              icon={LineChart}
              title="No metrics yet"
              description="Metrics turn a SQL query, a warehouse aggregation, or an event ratio into a tracked time series with anomaly detection. Create one to start collecting."
              action={
                slug && canWrite ? (
                  <Button asChild size="sm">
                    <Link to={projectPath(currentOrgSlug(), slug, '/metrics/new')} className="no-underline">
                      <Plus className="h-3.5 w-3.5" />
                      New metric
                    </Link>
                  </Button>
                ) : undefined
              }
            />
          </div>
        ) : (
          <Panel
            title="Catalog"
            subtitle={
              data
                ? `${
                    hasFilters && summary
                      ? `${formatNumber(visibleMetrics.length)} of ${countOf(summaryTotal, 'metric', 'metrics')}`
                      : `${formatNumber(total)} total`
                  }${isRefreshing ? ' · Updating…' : ''}`
                : undefined
            }
          >
            {/* The app's one filter bar: search, then "{Label}: {value}"
                chips that apply instantly. Native selects here drew a different
                height, font and dropdown from every other control. */}
            <FilterBar
              active={hasFilters}
              onClear={clearFilters}
              className="border-b px-4 py-2"
            >
              <FilterSearch things="metrics" value={searchInput} onValueChange={changeSearch} />
              <FilterSelect
                label="Status"
                value={statusFilter || ANY_FILTER}
                onValueChange={value => setServerFilter('status', value === ANY_FILTER ? '' : value)}
                options={STATUS_FILTER_OPTIONS}
              />
              <FilterSelect
                label="Kind"
                value={kindFilter || ANY_FILTER}
                onValueChange={value => setServerFilter('kind', value === ANY_FILTER ? '' : value)}
                options={KIND_FILTER_OPTIONS}
              />
              <FilterSelect
                label="Review status"
                value={reviewFilter || ANY_FILTER}
                onValueChange={value => setServerFilter('review', value === ANY_FILTER ? '' : value)}
                options={REVIEW_FILTER_OPTIONS}
              />
              {factTableFilter && (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  aria-label={`Stop showing only metrics that read ${factTableName}`}
                  onClick={() => setServerFilter('fact_table', '')}
                >
                  Reads {factTableName}
                  <X aria-hidden="true" />
                </Button>
              )}
            </FilterBar>
            {canWrite && selected.length > 0 && (
              <div
                className="flex flex-wrap items-center gap-2 border-b px-4 py-2 border-border-subtle bg-bg-sunken"
              >
                <span className="text-body-sm font-medium text-fg">
                  {selected.length} selected
                </span>
                {METRIC_STATUSES.map(status => (
                  <Button
                    key={status}
                    size="sm"
                    variant="outline"
                    disabled={bulkStatusMut.isPending}
                    onClick={() => bulkStatusMut.mutate(status)}
                  >
                    Set {METRIC_STATUS_LABEL[status].toLowerCase()}
                  </Button>
                ))}
                <Button
                  size="sm"
                  variant="outline"
                  disabled={bulkReviewMut.isPending}
                  onClick={() => bulkReviewMut.mutate()}
                >
                  Mark reviewed
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setSelectedIds(new Set())}
                >
                  Clear
                </Button>
                {(bulkStatusMut.isError || bulkReviewMut.isError) && (
                  <span className="text-caption text-danger">
                    {getErrorMessage(bulkStatusMut.error ?? bulkReviewMut.error)}
                  </span>
                )}
              </div>
            )}
            {isTruncated && (
              <div
                role="status"
                className="border-b px-4 py-2 text-body-sm border-border-subtle text-warning"
              >
                Showing {formatNumber(metrics.length)} of {formatNumber(total)} metrics.
                Narrow the list with a search or filter to reach the rest; reordering is off
                until the whole catalog is listed.
              </div>
            )}
            {metricsQuery.isLoading ? (
              <SectionSkeleton variant="rows" label="Loading metrics…" />
            ) : visibleMetrics.length === 0 ? (
              // Names what is filtering, the stat toggle included: it is not an
              // obvious control to undo. The one-click way out is the
              // filter bar's "Clear filters" directly above.
              <div
                className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-6 text-body-sm text-fg-tertiary"
              >
                <span>
                  {activeFilterLabels.length > 0
                    ? `No metrics match ${activeFilterLabels.join(', ')}.`
                    : 'No metrics match the current filters.'}
                </span>
              </div>
            ) : (
              <MetricsCatalogTable
                slug={slug}
                metrics={metrics}
                visibleMetrics={visibleMetrics}
                existingNames={existingNames}
                selectedIds={selectedIds}
                selectedCount={selected.length}
                allSelected={allSelected}
                canWrite={canWrite}
                canReorder={canReorder}
                isRefreshing={isRefreshing}
                trendPoints={trendPoints}
                nowMs={nowMs}
                coachTargetId={coachTargetId}
                scenarioMetricId={scenarioMetricId}
                onToggleAll={toggleAll}
                onToggleSelected={toggleSelected}
                onReorder={metricIds => reorderMut.mutate(metricIds)}
              />
            )}
          </Panel>
        ))}
    </div>
  )
}
