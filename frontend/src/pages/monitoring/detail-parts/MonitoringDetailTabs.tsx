import { useEffect, useState, type RefObject } from 'react'
import { GitBranch, GitCompareArrows, Grid3x3, Layers } from 'lucide-react'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { SeasonalityHeatmap } from '@/components/monitoring/seasonality-heatmap'
import { SectionSkeleton } from '@/components/states'
import { Card, CardContent } from '@/components/ui/card'
import type { PartialWindow } from '@/components/ui/chart'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DemoHistoryFillNotice } from '@/demo/DemoHistoryFillNotice'
import type { MetricRollupMode, MetricsGranularity } from '@/lib/metrics'
import type { MonitoringScope } from '@/lib/monitoring'
import type {
  EventMetricPoint,
  EventMetricsResponse,
  EventType,
  MetricDefinitionDetailResponse,
  MonitoringSignal,
} from '@/types'
import { BreakdownsTab } from '../BreakdownsTab'
import { DistributionTab, type DistributionScope } from '../DistributionTab'
import { VersionsTab } from '../VersionsTab'
import { VolumeTab } from '../VolumeTab'
import type { useChartAnnotations } from '../useChartAnnotations'
import type {
  MonitoringDetailSearch,
  MonitoringDetailSearchActions,
  MonitoringDetailTab,
} from '../useMonitoringDetailSearch'

export interface MonitoringDetailTabsProps {
  chartsRef: RefObject<HTMLDivElement | null>
  slug: string | undefined
  scope: MonitoringScope
  scopeId: string
  volumeLabel: string
  selectedTab: MonitoringDetailTab
  onSelectTab: (tab: MonitoringDetailTab) => void
  hasVersionColumn: boolean
  scanConfigId: string | null
  eventType: EventType | undefined
  metricDefinition: MetricDefinitionDetailResponse | undefined
  metricUnit: string | null
  metrics: EventMetricsResponse | undefined
  metricsIsPending: boolean
  chartData: EventMetricPoint[]
  chartIsLoading: boolean
  chartError: unknown
  onRetryChart: () => void
  chartEmptyDescription: string
  granularity: MetricsGranularity
  nativeGranularity: MetricsGranularity | null
  rollupMode: MetricRollupMode
  rollupPending: boolean
  rangeDays: number
  timeRange: { from: string; to: string }
  refetchInterval: number | false
  partialBuckets: PartialWindow | undefined
  metricSeriesLabel: string
  metricValueFormatter: ((value: number) => string) | undefined
  metricTooltipFormatter: ((value: number) => string) | undefined
  annotationsQuery: ReturnType<typeof useChartAnnotations>
  annotatePrefill: string | null
  onAnnotatePrefillConsumed: () => void
  dataEnd: string | null
  canWrite: boolean
  onAnnotate: ((bucket: string) => void) | undefined
  onGranularityChange: (granularity: MetricsGranularity) => void
  search: MonitoringDetailSearch
  searchActions: MonitoringDetailSearchActions
  metricEditPath: string
  distributionScope: DistributionScope | null
  latestSignal: MonitoringSignal | null
}

export function MonitoringDetailTabs({
  chartsRef,
  slug,
  scope,
  scopeId,
  volumeLabel,
  selectedTab,
  onSelectTab,
  hasVersionColumn,
  scanConfigId,
  eventType,
  metricDefinition,
  metricUnit,
  metrics,
  metricsIsPending,
  chartData,
  chartIsLoading,
  chartError,
  onRetryChart,
  chartEmptyDescription,
  granularity,
  nativeGranularity,
  rollupMode,
  rollupPending,
  rangeDays,
  timeRange,
  refetchInterval,
  partialBuckets,
  metricSeriesLabel,
  metricValueFormatter,
  metricTooltipFormatter,
  annotationsQuery,
  annotatePrefill,
  onAnnotatePrefillConsumed,
  dataEnd,
  canWrite,
  onAnnotate,
  onGranularityChange,
  search,
  searchActions,
  metricEditPath,
  distributionScope,
  latestSignal,
}: MonitoringDetailTabsProps) {
  // On a phone the tab strip scrolls; keep the active tab inside it, and fade
  // the right edge so the tabs past it are discoverable. The strip is
  // scrolled directly: scrollIntoView would also scroll the page to it. The
  // strip is held in state, not a ref: the page first paints a skeleton, and a
  // ref's effect keyed on the tab alone never re-ran once the strip mounted, so
  // a `?tab=breakdowns` deep link stayed scrolled to the start (F26).
  const [tabStrip, setTabStrip] = useState<HTMLDivElement | null>(null)
  useEffect(() => {
    const active = tabStrip?.querySelector<HTMLElement>('[role="tab"][data-state="active"]')
    if (!tabStrip || !active) return
    const left = active.offsetLeft
    const right = left + active.offsetWidth
    if (left < tabStrip.scrollLeft) tabStrip.scrollTo({ left: Math.max(0, left - 8) })
    else if (right > tabStrip.scrollLeft + tabStrip.clientWidth) {
      tabStrip.scrollTo({ left: right - tabStrip.clientWidth + 24 })
    }
  }, [selectedTab, tabStrip])

  return (
    /* The section nav's Monitoring entry and the mini chart's full-chart link scroll here. The anchor used to be a
       separate span with -mt-5, which cancelled the page gap and glued the
       tab strip to the card above it. */
    <div ref={chartsRef} className="min-w-0 scroll-mt-16">
      {/* Inside the anchor, so that jump lands on why a demo's
          chart is still short, not just below it. */}
      <DemoHistoryFillNotice className="mb-3" />
      <Tabs value={selectedTab} onValueChange={value => onSelectTab(value as MonitoringDetailTab)}>
        {/* The strip scrolls on its own on a phone instead of widening the
            page: five triggers do not fit 375px. */}
        <div
          ref={setTabStrip}
          className="tripl-scroll-x relative -mx-1 overflow-x-auto px-1 pr-8 [mask-image:linear-gradient(to_right,black_85%,transparent)] sm:pr-1 sm:[mask-image:none]"
        >
          <TabsList className="text-fg-muted">
            <TabsTrigger value="volume">{volumeLabel}</TabsTrigger>
            {hasVersionColumn && (
              <TabsTrigger value="versions">
                <GitBranch className="h-3.5 w-3.5" />
                By version
              </TabsTrigger>
            )}
            {scope !== 'metric' && (
              <TabsTrigger value="heatmap">
                <Grid3x3 className="h-3.5 w-3.5" />
                Heatmap
              </TabsTrigger>
            )}
            {scope !== 'metric' && (
              <TabsTrigger value="distribution">
                <GitCompareArrows className="h-3.5 w-3.5" />
                Distribution
              </TabsTrigger>
            )}
            {(scope === 'event' || scope === 'metric') && (
              <TabsTrigger value="breakdowns">
                <Layers className="h-3.5 w-3.5" />
                Breakdowns
              </TabsTrigger>
            )}
          </TabsList>
        </div>

        <TabsContent value="volume" className="space-y-6">
          <VolumeTab
            slug={slug}
            scope={scope}
            scopeId={scopeId}
            label={volumeLabel}
            metrics={metrics}
            metricUnit={metricUnit}
            chartData={chartData}
            chartIsLoading={chartIsLoading}
            chartError={chartError}
            onRetryChart={onRetryChart}
            chartEmptyDescription={chartEmptyDescription}
            chartColor={eventType?.color || metricDefinition?.color || undefined}
            granularity={granularity}
            nativeGranularity={nativeGranularity}
            rangeDays={rangeDays}
            timeRange={timeRange}
            partialBuckets={partialBuckets}
            seriesLabel={metricSeriesLabel}
            valueFormatter={metricValueFormatter}
            tooltipFormatter={metricTooltipFormatter}
            annotationsQuery={annotationsQuery}
            annotatePrefill={annotatePrefill}
            onAnnotatePrefillConsumed={onAnnotatePrefillConsumed}
            dataEnd={dataEnd}
            canWrite={canWrite}
            onAnnotate={onAnnotate}
            onRangeDaysChange={searchActions.setRangeDays}
            onGranularityChange={onGranularityChange}
          />
        </TabsContent>

        {hasVersionColumn && slug && (
          <TabsContent value="versions" className="space-y-4">
            <VersionsTab
              slug={slug}
              scope={scope}
              scopeId={scopeId}
              scanConfigId={scanConfigId}
              rangeDays={rangeDays}
              timeRange={timeRange}
              granularity={granularity}
              nativeGranularity={nativeGranularity}
              rollupMode={rollupMode}
              refetchInterval={refetchInterval}
              versionFilter={search.versionFilter}
              seriesLabel={metricSeriesLabel}
              valueFormatter={metricValueFormatter}
              tooltipFormatter={metricTooltipFormatter}
              onRangeDaysChange={searchActions.setRangeDays}
              onGranularityChange={onGranularityChange}
              onVersionFilterChange={searchActions.setVersionFilter}
              signal={latestSignal}
            />
          </TabsContent>
        )}

        <TabsContent value="heatmap">
          {metrics?.scan_config_id ? (
            <SeasonalityHeatmap
              slug={slug!}
              scanConfigId={metrics.scan_config_id}
              scopeType={scope}
              scopeRef={scopeId}
              rangeDays={rangeDays}
              timeRange={timeRange}
              color={eventType?.color || 'var(--chart-3)'}
            />
          ) : metricsIsPending ? (
            <SectionSkeleton variant="chart" label="Loading heatmap…" />
          ) : chartError && !metrics ? (
            <ErrorState
              title="Could not load the heatmap"
              error={chartError}
              onRetry={onRetryChart}
            />
          ) : (
            <Card>
              <CardContent>
                <EmptyState
                  icon={Grid3x3}
                  title="No scan for this scope yet"
                  description="Run a scan to see volume by weekday and hour."
                />
              </CardContent>
            </Card>
          )}
        </TabsContent>

        {slug && (
          <TabsContent value="distribution">
            <DistributionTab
              slug={slug}
              distributionScope={distributionScope}
              rangeDays={rangeDays}
              timeRange={timeRange}
              refetchInterval={refetchInterval}
              selectedField={search.distributionField}
              onSelectedFieldChange={searchActions.setDistributionField}
            />
          </TabsContent>
        )}

        {slug && (scope === 'event' || scope === 'metric') && (
          <TabsContent value="breakdowns">
            {rollupPending ? (
              // Same reason as the volume chart: no summed values for a
              // ratio metric while its definition is on the way.
              <SectionSkeleton variant="chart" label="Loading breakdowns…" />
            ) : (
              <BreakdownsTab
                slug={slug}
                scope={scope}
                scopeId={scopeId}
                rangeDays={rangeDays}
                timeRange={timeRange}
                granularity={granularity}
                rollupMode={rollupMode}
                refetchInterval={refetchInterval}
                column={search.breakdownColumn}
                selectedValues={search.breakdownValues}
                seriesLabel={metricSeriesLabel}
                valueFormatter={metricValueFormatter}
                tooltipFormatter={metricTooltipFormatter}
                metricEditPath={metricEditPath}
                nativeGranularity={nativeGranularity}
                onRangeDaysChange={searchActions.setRangeDays}
                onGranularityChange={onGranularityChange}
                onColumnChange={searchActions.setBreakdownColumn}
                onSelectedValuesChange={searchActions.setBreakdownValues}
              />
            )}
          </TabsContent>
        )}
      </Tabs>
    </div>
  )
}
