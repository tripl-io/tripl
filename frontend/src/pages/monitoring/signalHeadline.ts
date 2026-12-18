import { formatTimeOfDay, formatShortTimestamp } from '@/lib/datetime'
import { formatIncidentCount } from '@/lib/alertStatus'
import { formatRatioDelta, ratioDelta } from '@/lib/percentDelta'
import type { MetricsGranularity } from '@/lib/metrics'
import type { MonitoringSignal } from '@/types'

/** What one bucket of the flagged series spans, in the words a reader compares by. */
const BUCKET_SPAN: Partial<Record<MetricsGranularity, string>> = {
  '15min': '15 minutes',
  hour: 'one hour',
  '6h': 'six hours',
  day: 'one day',
  week: 'one week',
  month: 'one month',
}

/**
 * The flagged bucket as one scannable line: "6:00 PM · 45 vs 93 · −51% · one hour".
 *
 * The page also shows a 24h-vs-prior-24h change, which can point the other way
 * ("+38%, day so far" beside "−51%, one hour"). Both are right; they compare
 * different periods, so each figure is printed with its own period and the
 * signal's bucket leads, because it is what the reader came from.
 */
export function formatSignalHeadline(
  signal: Pick<MonitoringSignal, 'bucket' | 'actual_count' | 'expected_count'>,
  granularity: MetricsGranularity,
  /** The chart beside the line covers more than one day: a bare time of day would not say which. */
  spansDays = false,
): string {
  const sub = granularity === 'hour' || granularity === '15min'
  const when = sub && !spansDays ? formatTimeOfDay(signal.bucket) : formatShortTimestamp(signal.bucket)
  const parts = [
    when,
    `${formatIncidentCount(signal.actual_count)} vs ${formatIncidentCount(signal.expected_count)}`,
    formatRatioDelta(ratioDelta(signal.actual_count, signal.expected_count)),
  ]
  const span = BUCKET_SPAN[granularity]
  if (span) parts.push(span)
  return parts.join(' · ')
}
