import { useCallback, useMemo, useRef, useState } from 'react'
import { dayBoundaryTicks, formatDayTick, formatTick } from '@/components/ui/chart-format'
import type { MetricsGranularity } from '@/lib/metrics'

/**
 * X-axis tick props for a bucket axis. A sub-day series spanning two days or
 * more gets one tick per local day, labelled with the date alone; anything
 * shorter keeps recharts' spacing and the full bucket label.
 * `preserveStartEnd` keeps the first day when the axis is too narrow for every
 * tick — the default `preserveEnd` dropped it at 768px.
 */
export function useTimeAxisTicks(
  rows: Array<{ bucket: string }>,
  granularity: MetricsGranularity,
) {
  const ticks = useMemo(
    () => dayBoundaryTicks(rows.map(row => row.bucket), granularity),
    [rows, granularity],
  )
  return ticks
    ? {
        ticks,
        interval: 'preserveStartEnd' as const,
        tickFormatter: (value: unknown) => formatDayTick(String(value)),
      }
    : { tickFormatter: (value: unknown) => formatTick(String(value), granularity) }
}

/**
 * Track whether the chart's container has a positive on-screen size. Recharts'
 * ResponsiveContainer logs "The width(-1) and height(-1) of chart should be
 * greater than 0" when it mounts inside a zero-size parent (a collapsed tab, or
 * a collapsible mid-open animation). Gate the ResponsiveContainer on a real
 * measured size so recharts never receives -1. The wrapper keeps its fixed
 * height and `w-full` regardless, so nothing shifts while we wait for a size.
 *
 * A callback ref, not a mount-time effect: MiniMetricsChart attaches the ref
 * only once it has data, so an effect that ran once on mount found no element
 * and left a chart that later received points blank; and after data -> [] ->
 * data it kept observing the detached old node. The callback re-runs on every
 * attach and detach.
 */
export function useChartContainerReady() {
  const [ready, setReady] = useState(false)
  const observerRef = useRef<ResizeObserver | null>(null)

  const ref = useCallback((element: HTMLDivElement | null) => {
    observerRef.current?.disconnect()
    observerRef.current = null
    if (!element) {
      setReady(false)
      return
    }
    const measure = () => {
      const { width, height } = element.getBoundingClientRect()
      setReady(width > 0 && height > 0)
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    observerRef.current = observer
  }, [])

  return { ref, ready }
}
