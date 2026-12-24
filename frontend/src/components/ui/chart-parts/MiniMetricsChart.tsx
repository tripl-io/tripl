import { useId } from 'react'
import { ComposedChart, ResponsiveContainer } from 'recharts'
import { cn } from '@/lib/utils'
import { CHART_SURFACE_TAB_INDEX, formatAnomalyCount } from '@/components/ui/chart-format'
import { useTheme } from '@/components/theme-provider'
import type { EventMetricPoint } from '@/types'
import { SINGLE_SERIES_COLOR } from './chartData'
import { useChartContainerReady } from './chartHooks'
import { renderCountSeries } from './renderCountSeries'

interface MiniMetricsChartProps {
  data: EventMetricPoint[]
  className?: string
  color?: string
  height?: number
  label?: string
}

export function MiniMetricsChart({
  data,
  className,
  color,
  height = 72,
  label,
}: MiniMetricsChartProps) {
  const { chartStyle } = useTheme()
  const chartColor = color || SINGLE_SERIES_COLOR
  const gradientId = useId().replace(/:/g, '')
  const descId = useId()
  // Same gate as the full-size charts: a mini chart inside a collapsed card
  // mounted recharts at -1×-1 and logged a warning on every render.
  const { ref: containerRef, ready: containerReady } = useChartContainerReady()

  if (!data.length) {
    return (
      <div
        className={cn('flex items-center justify-center text-caption text-fg-tertiary', className)}
        style={{ height }}
      >
        No recent events
      </div>
    )
  }

  const anomalyCount = data.filter(point => point.is_anomaly).length
  const chartLabel = label ?? 'Metric trend chart'

  return (
    <div
      ref={containerRef}
      role="img"
      aria-label={chartLabel}
      aria-describedby={descId}
      className={cn('w-full', className)}
      style={{ height }}
    >
      <span id={descId} className="sr-only">
        {data.length} data points{anomalyCount > 0 ? `, ${formatAnomalyCount(anomalyCount)}` : ''}.
      </span>
      {containerReady ? (
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          data={data}
          margin={{ top: 4, right: 2, bottom: 2, left: 2 }}
          tabIndex={CHART_SURFACE_TAB_INDEX}
        >
          <defs>
            <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor={chartColor} stopOpacity={0.25} />
              <stop offset="95%" stopColor={chartColor} stopOpacity={0} />
            </linearGradient>
          </defs>
          {renderCountSeries({
            chartStyle,
            chartColor,
            gradientId,
            mini: true,
          })}
        </ComposedChart>
      </ResponsiveContainer>
      ) : null}
    </div>
  )
}
