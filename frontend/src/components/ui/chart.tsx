import { Fragment, useId, useMemo, useState } from 'react'
import {
  Area,
  ComposedChart,
  CartesianGrid,
  ErrorBar,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { cn } from '@/lib/utils'
import { useMediaQuery } from '@/hooks/useMediaQuery'
import {
  axisWidthForValues,
  CHART_SURFACE_TAB_INDEX,
  EVENTS_NOUN,
  formatAnomalyCount,
  formatTooltipLabel,
  seriesNounPlural,
  summarizeAnomalies,
  summarizeForecastRange,
  summarizeValues,
  type SeriesNoun,
} from '@/components/ui/chart-format'
import { formatCompactNumber, formatNumber } from '@/lib/format'
import type { MetricsGranularity } from '@/lib/metrics'
import { useTheme } from '@/components/theme-provider'
import type {
  ChartAnnotation,
  EventMetricPoint,
  ForecastPoint,
  PlannedEvent,
} from '@/types'
import { snapPlannedEventsToBuckets } from '@/lib/plannedEvents'
import { isAutomaticAnnotation, truncateAnnotationLabel } from '@/lib/chartAnnotations'
import { useShowReleases } from '@/hooks/useShowReleases'
import { ChartViewToggle, MetricsDataTable } from '@/components/ui/chart-table'
import {
  buildChartData,
  collectChartYValues,
  curveFor,
  DEFAULT_SIGMA_THRESHOLD,
  hasExpectedDot,
  padChartData,
  POINT_DOTS_MAX_POINTS,
  SINGLE_SERIES_COLOR,
  snapAnnotationsToBuckets,
  withPlannedNotes,
  type ChartDataPoint,
  type PartialWindow,
} from './chart-parts/chartData'
import { useChartContainerReady, useTimeAxisTicks } from './chart-parts/chartHooks'
import { CustomTooltip } from './chart-parts/ChartTooltips'
import {
  AnomalyMark,
  AutomaticAnnotationLabel,
  ChartLegend,
  ShowReleasesToggle,
} from './chart-parts/ChartMarks'
import { renderCountSeries } from './chart-parts/renderCountSeries'

// eslint-disable-next-line react-refresh/only-export-components
export { buildChartData, hasExpectedDot, padChartData, SINGLE_SERIES_COLOR } from './chart-parts/chartData'
export type { PartialWindow } from './chart-parts/chartData'
export { CustomTooltip, MultiSeriesTooltip } from './chart-parts/ChartTooltips'
export { AnomalyMark, AutomaticAnnotationLabel, ChartLegend } from './chart-parts/ChartMarks'
export { MetricsMultiSeriesChart } from './chart-parts/MetricsMultiSeriesChart'
export { MiniMetricsChart } from './chart-parts/MiniMetricsChart'
// eslint-disable-next-line react-refresh/only-export-components
export { renderCountSeries } from './chart-parts/renderCountSeries'

interface MetricsChartProps {
  data: EventMetricPoint[]
  forecast?: ForecastPoint[]
  annotations?: ChartAnnotation[]
  /**
   * Expected windows (F18; planned events in the API): each window is
   * shaded, and a flagged bucket inside one is drawn muted and named in the
   * tooltip.
   */
  plannedEvents?: PlannedEvent[]
  className?: string
  color?: string
  height?: number
  granularity?: MetricsGranularity
  /** What the values count; the pair form pluralizes ("1 event"). */
  seriesLabel?: SeriesNoun
  /**
   * Optional formatter for the numeric values on the Y axis and in the
   * tooltip (e.g. percent-unit catalog metrics render stored fractions ×100).
   * The formatted string carries its own unit, so the tooltip skips the
   * `seriesLabel` suffix. When omitted, the chart keeps its default
   * compact-count ticks and `value seriesLabel` tooltip lines.
   */
  valueFormatter?: (value: number) => string
  /**
   * Formats the tooltip values when they need more than the axis does: a tick
   * leaves a trailing unit off ('0.0045'), the tooltip spells the value out
   * ('0.0045 s', '$1,234'). Falls back to `valueFormatter`. Like it, the
   * string carries its own unit, so the `seriesLabel` suffix is skipped.
   */
  tooltipFormatter?: (value: number) => string
  /**
   * The sigma threshold the detector actually scored this scope with, served on
   * the metrics response as `sigma_threshold`: the PROJECT setting, narrowed by
   * any false-positive scope override (`metrics_service._apply_scope_sigma_override`).
   * The confidence band is drawn as `expected ± sigmaThreshold * stddev` using
   * the STORED effective stddev, so a flagged point sits outside the band.
   * Falls back to `DEFAULT_SIGMA_THRESHOLD` when the payload carries none.
   */
  sigmaThreshold?: number
  /**
   * Clamp the confidence and forecast bands at zero. A count cannot be
   * negative, but `expected - k·σ` can, and the band then dragged the axis
   * below zero on every quiet scope. Defaults to on for count series — no
   * `valueFormatter` — and off for catalog metrics, which may be signed.
   */
  nonNegative?: boolean
  /**
   * The window the reader asked for. The x-axis is padded with empty buckets
   * out to it, so a series that starts late in a 30-day range is drawn at its
   * real position rather than stretched edge-to-edge.
   */
  from?: string
  to?: string
  /**
   * Rolled-up buckets the data does not fully cover. A 30-day chart in
   * days starts mid-day and ends at "now", so its first and last buckets hold
   * a fraction of a day and drew as cliffs. They are drawn dashed with a
   * hollow point and named in the tooltip instead. `first` is the instant the
   * data starts inside the first bucket, `last` the instant it runs through in
   * the last one.
   */
  partial?: PartialWindow
  /** Draw the legend under the plot: only the marks the chart has. */
  legend?: boolean
  /** Offer a "Show as table" toggle so every bucket is readable by keyboard and screen reader. */
  allowTableView?: boolean
}

export function MetricsChart({
  data,
  forecast,
  annotations,
  plannedEvents,
  className,
  color,
  height = 300,
  granularity = 'hour',
  seriesLabel = EVENTS_NOUN,
  valueFormatter,
  tooltipFormatter,
  sigmaThreshold = DEFAULT_SIGMA_THRESHOLD,
  nonNegative,
  from,
  to,
  partial,
  legend = false,
  allowTableView = true,
}: MetricsChartProps) {
  const [viewMode, setViewMode] = useState<'chart' | 'table'>('chart')
  const { chartStyle } = useTheme()
  const chartColor = color || SINGLE_SERIES_COLOR
  const gradientId = useId().replace(/:/g, '')
  const descId = useId()
  const clampAtZero = nonNegative ?? valueFormatter === undefined
  const chartData = useMemo(
    () =>
      withPlannedNotes(
        padChartData(
          buildChartData(data, forecast, sigmaThreshold, clampAtZero, partial),
          { from, to: forecast?.length ? undefined : to },
          granularity,
        ),
        plannedEvents,
      ),
    [data, forecast, sigmaThreshold, clampAtZero, partial, from, to, granularity, plannedEvents],
  )
  const plannedWindows = useMemo(
    () => snapPlannedEventsToBuckets(plannedEvents, chartData),
    [plannedEvents, chartData],
  )
  const [showReleases, setShowReleases] = useShowReleases()
  // Two release labels in a phone-wide plot ran into each other; the icon and
  // its tooltip stay, the text goes.
  const narrowPlot = useMediaQuery('(max-width: 639px)')
  const allSnappedAnnotations = useMemo(
    () => snapAnnotationsToBuckets(annotations, chartData, to),
    [annotations, chartData, to],
  )
  // The toggle hides release and API markers only; manual ones always draw.
  const hasAutomaticAnnotations = allSnappedAnnotations.some(isAutomaticAnnotation)
  const snappedAnnotations = useMemo(
    () => showReleases
      ? allSnappedAnnotations
      : allSnappedAnnotations.filter(annotation => !isAutomaticAnnotation(annotation)),
    [allSnappedAnnotations, showReleases],
  )
  const { ref: containerRef, ready: containerReady } = useChartContainerReady()
  const yAxisWidth = useMemo(
    () => axisWidthForValues(collectChartYValues(chartData), valueFormatter ?? formatCompactNumber),
    [chartData, valueFormatter],
  )
  const xAxisTicks = useTimeAxisTicks(chartData, granularity)
  const bucketIndex = useMemo(
    () => new Map(chartData.map((row, index) => [row.bucket, index])),
    [chartData],
  )

  if (!data.length) {
    return (
      <div className={cn('flex items-center justify-center text-fg-tertiary text-body', className)} style={{ height }}>
        No metrics data available
      </div>
    )
  }

  const anomalyCount = data.filter(point => point.is_anomaly).length
  const spokenValue = tooltipFormatter ?? valueFormatter ?? formatNumber
  const forecastBuckets = (forecast ?? []).map(point => point.bucket)
  const hasPartial = Boolean(partial?.first || partial?.last)
  const curve = curveFor(data.length)
  const hasExpected = chartData.some(point => point.expected_count != null)
  const hasBand = chartData.some(point => point.band)
  const sigmaLabel = Number.isFinite(sigmaThreshold) && sigmaThreshold > 0
    ? sigmaThreshold
    : DEFAULT_SIGMA_THRESHOLD
  // "Actual" alone names the one line the plot already shows, so the legend
  // appears only once there is a second mark to explain.
  const showLegend = legend && (
    hasExpected || hasBand || anomalyCount > 0 || hasPartial || forecastBuckets.length > 0
  )
  const hasFooter = showLegend || hasAutomaticAnnotations || allowTableView

  const chart = (
    <div
      ref={containerRef}
      role="img"
      aria-label={`${seriesNounPlural(seriesLabel)} over time`}
      aria-describedby={descId}
      className={cn('w-full', !hasFooter && className)}
      style={{ height }}
    >
      <div id={descId} className="sr-only">
        {data.length} data points. {summarizeValues(data, granularity, spokenValue)}
        {/* The separating spaces sit OUTSIDE the spans: an accessible name or
            description is built from each element's trimmed text, so a space
            inside a span was dropped and the sentences ran together
            ("points.1 anomaly"). */}
        {anomalyCount > 0 && (
          <>
            {' '}
            <span data-testid="anomaly-dot">
              {formatAnomalyCount(anomalyCount)}:{' '}
              {summarizeAnomalies(
                chartData.filter((row): row is ChartDataPoint & { count: number } => row.count != null),
                granularity,
                spokenValue,
              )}.
            </span>
          </>
        )}
        {forecastBuckets.length > 0 && (
          <>
            {' '}
            <span data-testid="forecast-point">
              {summarizeForecastRange(forecastBuckets, granularity)}.
            </span>
          </>
        )}
        {hasPartial && (
          <>
            {' '}
            <span data-testid="partial-buckets">
              {partial?.first && partial?.last
                ? 'The first and last buckets are partial.'
                : partial?.first
                  ? 'The first bucket is partial.'
                  : 'The last bucket is partial.'}
            </span>
          </>
        )}
        {plannedWindows.length > 0 && (
          <>
            {' '}
            {plannedWindows.map((window, index) => (
              <Fragment key={window.id}>
                {index > 0 && '; '}
                <span data-testid="planned-window">
                  Expected window: {window.label}, {formatTooltipLabel(window.x1, granularity)} to{' '}
                  {formatTooltipLabel(window.x2, granularity)}
                </span>
              </Fragment>
            ))}
            .
          </>
        )}
        {/* Humanized like every other bucket in this summary, and separated:
            the raw ISO instants used to run together
            ("2026-09-24T10:00:00Z: Deploy2026-…"). */}
        {snappedAnnotations.length > 0 && (
          <>
            {' '}
            {snappedAnnotations.map((annotation, index) => (
              <Fragment key={annotation.id}>
                {index > 0 && '; '}
                <span data-testid="chart-annotation">
                  {formatTooltipLabel(annotation.bucket, granularity)}: {annotation.label}
                </span>
              </Fragment>
            ))}
            .
          </>
        )}
      </div>
      {containerReady ? (
        <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          data={chartData}
          margin={{ top: 8, right: 8, bottom: 0, left: 0 }}
          tabIndex={CHART_SURFACE_TAB_INDEX}
        >
          <defs>
            <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor={chartColor} stopOpacity={0.3} />
              <stop offset="95%" stopColor={chartColor} stopOpacity={0} />
            </linearGradient>
          </defs>
          <CartesianGrid strokeDasharray="3 3" className="stroke-border" vertical={false} />
          <XAxis
            dataKey="bucket"
            {...xAxisTicks}
            className="text-body-sm fill-fg-tertiary"
            tickLine={false}
            axisLine={false}
            tickMargin={8}
          />
          <YAxis
            tickFormatter={valueFormatter ?? formatCompactNumber}
            className="text-body-sm fill-fg-tertiary"
            tickLine={false}
            axisLine={false}
            tickMargin={8}
            width={yAxisWidth}
          />
          <Tooltip
            content={
              <CustomTooltip
                granularity={granularity}
                seriesLabel={seriesLabel}
                valueFormatter={valueFormatter}
                tooltipFormatter={tooltipFormatter}
              />
            }
          />
          {/* Expected windows (F18): a soft wash over each window, behind
              everything else, labelled near its top. The label sits one line
              below the top edge, where release, API and manual markers put
              theirs: on a phone a marker just left of a window drew its label
              over the window's, and both read as garbage. */}
          {plannedWindows.map(window => (
            <ReferenceArea
              key={window.id}
              x1={window.x1}
              x2={window.x2}
              fill="var(--fg-faint)"
              fillOpacity={0.12}
              stroke="var(--fg-subtle)"
              strokeOpacity={0.4}
              strokeDasharray="3 3"
              ifOverflow="extendDomain"
              label={{
                value: truncateAnnotationLabel(window.label),
                position: 'insideTop',
                // recharts' default is 5, the marker labels' row.
                offset: 18,
                fill: 'var(--fg-tertiary)',
                fontSize: 'var(--text-micro)',
              }}
            />
          ))}
          {/* Normal range — recharts renders a 2-tuple dataKey as a vertical
              range area, a soft fill where consecutive buckets carry one. */}
          <Area
            type={curve}
            dataKey="band"
            stroke="none"
            fill="var(--fg-faint)"
            fillOpacity={0.1}
            isAnimationActive={false}
            connectNulls={false}
            activeDot={false}
            legendType="none"
          />
          {/* Expected value: dashed where buckets run together (every bucket
              the detector scored stores its baseline), and a
              hollow point with its normal-range whisker where a bucket carries
              one alone — a flagged bucket, or history scored before baselines
              were stored. */}
          <Line
            type={curve}
            dataKey="expected_count"
            stroke="var(--fg-subtle)"
            strokeDasharray="4 4"
            strokeWidth={1.5}
            dot={(props: { cx?: number; cy?: number; payload?: ChartDataPoint }) => {
              // Per point, not per chart: a flagged or isolated expected value
              // keeps its hollow point however long the chart is, and a run of
              // scored buckets stays a plain dashed line.
              if (!hasExpectedDot(props.payload) || props.cx === undefined || props.cy === undefined) {
                return <></>
              }
              return (
                <circle
                  cx={props.cx}
                  cy={props.cy}
                  r={3}
                  fill="var(--background)"
                  stroke="var(--fg-subtle)"
                  strokeWidth={1.5}
                  data-testid="expected-point"
                />
              )
            }}
            activeDot={false}
            isAnimationActive={false}
            connectNulls={false}
          >
            <ErrorBar dataKey="expected_error" width={6} stroke="var(--fg-subtle)" strokeWidth={1.5} direction="y" />
          </Line>
          {renderCountSeries({
            chartStyle,
            chartColor,
            gradientId,
            mini: false,
            curve,
            dataKey: hasPartial ? 'solid_count' : 'count',
            pointDots: data.length <= POINT_DOTS_MAX_POINTS,
          })}
          {/* A partial first/last bucket: dashed, with a hollow point, so a
              day that is only half over does not read as a drop. */}
          {hasPartial && chartStyle !== 'bar' && (
            <Line
              type="linear"
              dataKey="partial_count"
              stroke={chartColor}
              strokeDasharray="4 3"
              strokeWidth={2}
              isAnimationActive={false}
              connectNulls={false}
              dot={(props: { cx?: number; cy?: number; payload?: ChartDataPoint }) => {
                const point = props.payload
                if (!point || (!point.partial_from && !point.partial_through)) return <></>
                if (point.is_anomaly) {
                  return (
                    <AnomalyMark
                      cx={props.cx}
                      cy={props.cy}
                      direction={point.anomaly_direction}
                      mini={false}
                      planned={Boolean(point.planned_event_id)}
                    />
                  )
                }
                if (props.cx === undefined || props.cy === undefined) return <></>
                return (
                  <circle
                    cx={props.cx}
                    cy={props.cy}
                    r={3.5}
                    fill="var(--background)"
                    stroke={chartColor}
                    strokeWidth={2}
                    data-testid="partial-point"
                  />
                )
              }}
              activeDot={{ r: 4, strokeWidth: 0 }}
              legendType="none"
            />
          )}
          {/* Forecast: a hollow point with a whisker for its likely range, in
              a neutral ink, not a line from the last actual. */}
          <Line
            type="linear"
            dataKey="forecast_expected"
            stroke="var(--fg-subtle)"
            strokeDasharray="2 3"
            strokeWidth={1.25}
            dot={{ r: 3.5, fill: 'var(--background)', stroke: 'var(--fg-subtle)', strokeWidth: 1.5 }}
            activeDot={{ r: 4, fill: 'var(--fg-subtle)', strokeWidth: 0 }}
            isAnimationActive={false}
            connectNulls={false}
          >
            <ErrorBar dataKey="forecast_error" width={6} stroke="var(--fg-subtle)" strokeWidth={1.25} direction="y" />
          </Line>
          {snappedAnnotations.map(annotation => {
            // Inside the plot, on the side with room: `top` drew the label
            // above the plot area, where the right edge clipped a label on
            // the newest bucket ("injected dem…"). A line in the
            // right half puts its label to its left, and vice versa.
            const rightHalf = (bucketIndex.get(annotation.bucket) ?? 0) > (chartData.length - 1) / 2
            const position = rightHalf ? 'insideTopRight' : 'insideTopLeft'
            const automatic = isAutomaticAnnotation(annotation)
            return (
              <ReferenceLine
                key={annotation.id}
                x={annotation.bucket}
                stroke={annotation.color}
                strokeDasharray="2 3"
                // Release and API markers recede behind the ones people placed (#256).
                strokeWidth={automatic ? 1 : 1.5}
                strokeOpacity={automatic ? 0.7 : 1}
                label={
                  automatic
                    ? {
                        position,
                        content: (props: { x?: number | string; y?: number | string }) => (
                          <AutomaticAnnotationLabel
                            x={typeof props.x === 'number' ? props.x : undefined}
                            y={typeof props.y === 'number' ? props.y : undefined}
                            anchor={rightHalf ? 'end' : 'start'}
                            annotation={annotation}
                            iconOnly={narrowPlot}
                          />
                        ),
                      }
                    : {
                        value: truncateAnnotationLabel(annotation.label),
                        position,
                        fill: annotation.color,
                        fontSize: 'var(--text-micro)',
                      }
                }
                ifOverflow="extendDomain"
              />
            )
          })}
        </ComposedChart>
        </ResponsiveContainer>
      ) : null}
    </div>
  )

  if (!hasFooter) return chart
  const showingTable = allowTableView && viewMode === 'table'
  return (
    <div className={cn('w-full', className)}>
      {showingTable ? (
        <MetricsDataTable
          rows={chartData}
          granularity={granularity}
          seriesLabel={seriesLabel}
          formatValue={spokenValue}
          height={height}
          annotations={snappedAnnotations}
          plannedWindows={plannedWindows}
        />
      ) : (
        chart
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1">
        {!showingTable && showLegend && (
          <ChartLegend
            color={chartColor}
            expected={hasExpected}
            band={hasBand ? sigmaLabel : null}
            anomaly={anomalyCount > 0}
            partial={hasPartial}
            forecast={forecastBuckets.length > 0}
            inline
          />
        )}
        {hasAutomaticAnnotations && (
          <ShowReleasesToggle checked={showReleases} onCheckedChange={setShowReleases} inline />
        )}
        {allowTableView && (
          <div className="ml-auto">
            <ChartViewToggle
              viewMode={viewMode}
              onToggle={() => setViewMode(prev => (prev === 'chart' ? 'table' : 'chart'))}
            />
          </div>
        )}
      </div>
    </div>
  )
}
