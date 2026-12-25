import { Area, Bar, Line } from 'recharts'
import type { ChartStyle } from '@/components/theme-provider'
import type { ChartDataPoint, CurveType } from './chartData'
import { AnomalyBar, type AnomalyBarProps, AnomalyMark } from './ChartMarks'

// The main volume series keeps `isAnimationActive={false}`, matching the band /
// forecast series above. MetricsChart mounts its ResponsiveContainer only once
// `useChartContainerReady` reports a real size (and TabMetricsCard nests it in a
// Collapsible), so recharts sees a late/resizing mount — exactly the case where
// an *animated* Area/Line can settle into its empty enter-frame and never paint.
// When the series is count-only (the events-metrics `events_total` response has
// no expected/band series to fall back on) that left the whole plot blank while
// the axes still rendered from the count domain.
// Exported for unit tests only — recharts never paints in jsdom, so the
// animation flag is asserted on the returned element rather than on pixels.
export function renderCountSeries({
  chartStyle,
  chartColor,
  gradientId,
  mini,
  curve = 'monotone',
  dataKey = 'count',
  pointDots = false,
}: {
  chartStyle: ChartStyle
  chartColor: string
  gradientId: string
  mini: boolean
  /** `linear` for a coarse or sparse series. */
  curve?: CurveType
  /** `solid_count` when a partial bucket is split off onto its own dashed line. */
  dataKey?: 'count' | 'solid_count'
  /** A small dot on every measured point of a sparse series. */
  pointDots?: boolean
}) {
  const anomalyDot = (props: { cx?: number | null; cy?: number | null; payload?: ChartDataPoint }) => {
    if (props.cx == null || props.cy == null) return <></>
    if (!props.payload?.is_anomaly) {
      if (!pointDots || props.payload?.count == null) return <></>
      return <circle cx={props.cx} cy={props.cy} r={2} fill={chartColor} data-testid="point-dot" />
    }
    return (
      <AnomalyMark
        cx={props.cx}
        cy={props.cy}
        direction={props.payload.anomaly_direction}
        mini={mini}
        planned={Boolean(props.payload.planned_event_id)}
      />
    )
  }

  if (chartStyle === 'bar') {
    // Bars keep every bucket: a partial one is drawn faded instead.
    return (
      <Bar
        dataKey="count"
        fill={chartColor}
        radius={[2, 2, 0, 0]}
        isAnimationActive={false}
        shape={(props: AnomalyBarProps) => <AnomalyBar {...props} chartColor={chartColor} />}
      />
    )
  }

  if (chartStyle === 'line-only') {
    return (
      <Line
        type={curve}
        dataKey={dataKey}
        stroke={chartColor}
        strokeWidth={2}
        isAnimationActive={false}
        dot={anomalyDot}
        activeDot={mini ? false : { r: 4, strokeWidth: 0 }}
      />
    )
  }

  return (
    <Area
      type={curve}
      dataKey={dataKey}
      stroke={chartColor}
      fill={`url(#${gradientId})`}
      strokeWidth={2}
      isAnimationActive={false}
      dot={anomalyDot}
      activeDot={mini ? false : { r: 4, strokeWidth: 0 }}
    />
  )
}
