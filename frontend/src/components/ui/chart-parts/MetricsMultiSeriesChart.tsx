import { useId, useMemo, useState } from 'react'
import {
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { cn } from '@/lib/utils'
import { COARSE_POINTER_QUERY, useMediaQuery } from '@/hooks/useMediaQuery'
import {
  axisWidthForValues,
  CHART_SURFACE_TAB_INDEX,
  EVENTS_NOUN,
  formatAnomalyCount,
  SERIES_COLORS,
  seriesNounPlural,
  summarizeAnomalies,
  summarizeValues,
  type SeriesNoun,
} from '@/components/ui/chart-format'
import { formatCompactNumber, formatNumber } from '@/lib/format'
import type { MetricsGranularity } from '@/lib/metrics'
import type { EventMetricPoint } from '@/types'
import { ChartViewToggle, MetricsMultiSeriesTable } from '@/components/ui/chart-table'
import { collectMultiSeriesYValues, curveFor, padRows } from './chartData'
import { useChartContainerReady, useTimeAxisTicks } from './chartHooks'
import { MultiSeriesTooltip } from './ChartTooltips'
import { AnomalyMark } from './ChartMarks'

interface MetricsMultiSeriesChartProps {
  series: Array<{
    label: string
    data: EventMetricPoint[]
    color?: string
    /**
     * SVG dash pattern. The palette has eight hues, so a ninth series reuses
     * the first one's colour and needs a second cue to stay distinguishable.
     */
    dash?: string
    isHighlighted?: boolean
  }>
  className?: string
  height?: number
  granularity?: MetricsGranularity
  /** See MetricsChartProps.seriesLabel. */
  seriesLabel?: SeriesNoun
  emptyLabel?: string
  /**
   * Optional formatter for Y-axis ticks and tooltip values, mirroring
   * `MetricsChartProps.valueFormatter` (percent-unit catalog metrics render
   * stored fractions ×100). The formatted string carries its own unit, so the
   * tooltip skips the `seriesLabel` suffix. When omitted, the chart keeps its
   * default compact-count ticks and `value seriesLabel` tooltip lines.
   */
  valueFormatter?: (value: number) => string
  /** See MetricsChartProps.tooltipFormatter. */
  tooltipFormatter?: (value: number) => string
  /** See MetricsChartProps.from / .to. */
  from?: string
  to?: string
  /** Offer a "Show as table" toggle so every bucket is readable by keyboard and screen reader. */
  allowTableView?: boolean
}

export function MetricsMultiSeriesChart({
  series,
  className,
  height = 300,
  granularity = 'hour',
  seriesLabel = EVENTS_NOUN,
  emptyLabel = 'No breakdown metrics available',
  valueFormatter,
  tooltipFormatter,
  from,
  to,
  allowTableView = true,
}: MetricsMultiSeriesChartProps) {
  const [viewMode, setViewMode] = useState<'chart' | 'table'>('chart')
  // On a phone the finger sits on the plot and the tooltip beside it covered
  // the y-axis: pin it to the top edge instead, free to leave the plot.
  const coarsePointer = useMediaQuery(COARSE_POINTER_QUERY)
  const chartSeries = useMemo(
    () => series
      .filter(item => item.data.length > 0)
      .map((item, index) => ({
        ...item,
        key: `series_${index}`,
        color: item.color ?? SERIES_COLORS[index % SERIES_COLORS.length],
        hasAnomaly: item.data.some(point => point.is_anomaly),
      })),
    [series],
  )
  const chartData = useMemo(() => {
    const rows = new Map<string, Record<string, string | number | boolean>>()
    for (const item of chartSeries) {
      for (const point of item.data) {
        const row = rows.get(point.bucket) ?? { bucket: point.bucket }
        row[item.key] = point.count
        row[`${item.key}__anomaly`] = point.is_anomaly
        // Read back by the tooltip's anomaly line.
        if (point.anomaly_direction) row[`${item.key}__direction`] = point.anomaly_direction
        if (point.z_score != null) row[`${item.key}__z`] = point.z_score
        rows.set(point.bucket, row)
      }
    }
    const sorted = Array.from(rows.values()).sort((left, right) =>
      String(left.bucket).localeCompare(String(right.bucket)),
    ) as Array<Record<string, string | number | boolean> & { bucket: string }>
    return padRows(sorted, { from, to }, granularity, bucket => ({ bucket }))
  }, [chartSeries, from, to, granularity])
  const { ref: containerRef, ready: containerReady } = useChartContainerReady()
  const yAxisWidth = useMemo(
    () => axisWidthForValues(collectMultiSeriesYValues(chartData), valueFormatter ?? formatCompactNumber),
    [chartData, valueFormatter],
  )
  const xAxisTicks = useTimeAxisTicks(chartData, granularity)
  const descId = useId()

  if (!chartSeries.length || !chartData.length) {
    return (
      <div className={cn('flex items-center justify-center text-fg-tertiary text-body', className)} style={{ height }}>
        {emptyLabel}
      </div>
    )
  }

  const spokenValue = tooltipFormatter ?? valueFormatter ?? formatNumber
  const chart = (
    <div
      ref={containerRef}
      role="img"
      aria-label={`${seriesNounPlural(seriesLabel)} breakdown over time`}
      // role="img" makes its children presentational, so the summary is only
      // read through this reference.
      aria-describedby={descId}
      className={cn('w-full', !allowTableView && className)}
      style={{ height }}
    >
      <div id={descId} className="sr-only">
        <p>Chart with {chartSeries.length} series: {chartSeries.map(s => s.label).join(', ')}.</p>
        {chartSeries.map(item => {
          const anomalies = item.data.filter(point => point.is_anomaly).length
          return (
            <p key={item.key}>
              {item.label}:{' '}
              {anomalies > 0 &&
                `${formatAnomalyCount(anomalies)}: ${summarizeAnomalies(item.data, granularity, spokenValue)}. `}
              {summarizeValues(item.data, granularity, spokenValue)}
            </p>
          )
        })}
      </div>
      {containerReady ? (
        <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          data={chartData}
          margin={{ top: 8, right: 8, bottom: 0, left: 0 }}
          tabIndex={CHART_SURFACE_TAB_INDEX}
        >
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
            position={coarsePointer ? { y: 0 } : undefined}
            allowEscapeViewBox={coarsePointer ? { y: true } : undefined}
            content={
              <MultiSeriesTooltip
                granularity={granularity}
                seriesLabel={seriesLabel}
                valueFormatter={valueFormatter}
                tooltipFormatter={tooltipFormatter}
              />
            }
          />
          {chartSeries.map(item => (
            <Line
              key={item.key}
              type={curveFor(chartData.length)}
              dataKey={item.key}
              name={item.label}
              stroke={item.color}
              strokeWidth={item.isHighlighted ? 3 : 2}
              strokeOpacity={item.isHighlighted ? 1 : 0.82}
              strokeDasharray={item.dash}
              // Static, like the main volume series: animating up to eight
              // lines of a few hundred points each janked every range change.
              isAnimationActive={false}
              // The dot renderer runs once per point, so a series with nothing
              // flagged skips it entirely instead of drawing empty fragments.
              dot={!item.hasAnomaly ? false : (props: { cx?: number; cy?: number; payload?: Record<string, unknown> }) => {
                if (!props.payload?.[`${item.key}__anomaly`]) return <></>
                const direction = props.payload[`${item.key}__direction`]
                return (
                  <AnomalyMark
                    cx={props.cx}
                    cy={props.cy}
                    direction={direction === 'spike' || direction === 'drop' ? direction : null}
                    mini={false}
                  />
                )
              }}
              activeDot={{ r: item.isHighlighted ? 5 : 4, strokeWidth: 0 }}
              connectNulls={false}
            />
          ))}
        </ComposedChart>
        </ResponsiveContainer>
      ) : null}
    </div>
  )

  if (!allowTableView) return chart
  const showingTable = viewMode === 'table'
  return (
    <div className={cn('w-full', className)}>
      {showingTable ? (
        <MetricsMultiSeriesTable
          series={chartSeries}
          rows={chartData}
          granularity={granularity}
          seriesLabel={seriesLabel}
          formatValue={spokenValue}
          height={height}
        />
      ) : (
        chart
      )}
      <div className="mt-2 flex items-center justify-end">
        <ChartViewToggle
          viewMode={viewMode}
          onToggle={() => setViewMode(prev => (prev === 'chart' ? 'table' : 'chart'))}
        />
      </div>
    </div>
  )
}
