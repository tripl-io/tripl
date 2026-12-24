import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import { StatValueSkeleton } from '@/components/states'
import { formatNumber } from '@/lib/format'
import type { MetricDefinitionListResponse } from '@/types'
import type { SignalFilter } from './metricsCatalogHelpers'

interface MetricsCatalogStatsProps {
  summary: MetricDefinitionListResponse | undefined
  summaryTotal: number
  active: number
  anomalyCount: number
  staleCount: number
  signalFilter: SignalFilter | null
  onToggleSignalFilter: (filter: SignalFilter) => void
}

export function MetricsCatalogStats({
  summary,
  summaryTotal,
  active,
  anomalyCount,
  staleCount,
  signalFilter,
  onToggleSignalFilter,
}: MetricsCatalogStatsProps) {
  return (
    // First run: no strip of zeroes over the empty state, as on Events
    // and Scans.
    <MiniStatStrip boxed phoneGrid>
      {/* Pending values are a skeleton bar with no tone, never "—" or a
          green 0 that reads as an answer (#237). */}
      <MiniStat label="Metrics" value={summary ? formatNumber(summaryTotal) : <StatValueSkeleton />} />
      {/* Neutral at zero, not green: no active metric is not praise. */}
      <MiniStat
        label="Active"
        value={summary ? formatNumber(active) : <StatValueSkeleton />}
        tone={summary && active > 0 ? 'success' : 'neutral'}
      />
      {/* A pressable stat doubles as a one-click table filter:
          MiniStat renders the <button aria-pressed>
          itself and cancels its own hover padding, so the phone grid's
          second row lines up with the first. */}
      <MiniStat
        // Scoped label, not the bare word "Anomalies": this counts CATALOG
        // METRICS whose latest scan still carries a signal, while the
        // sidebar's "Anomalies" badge is every significant open signal
        // across every scope (event, event type, project total). A project
        // whose anomalies all sit outside the metric catalog therefore
        // renders 0 here beside a red 3 in the nav ~300px away, and a
        // reader stops trusting both numbers. "With" keeps
        // that scope beside the "Metrics" tile without repeating it.
        label="With anomalies"
        value={
          summary ? (
            <span className={anomalyCount > 0 ? 'text-danger' : undefined}>
              {formatNumber(anomalyCount)}
            </span>
          ) : (
            <StatValueSkeleton />
          )
        }
        tone={summary && anomalyCount > 0 ? 'danger' : 'neutral'}
        onPress={() => onToggleSignalFilter('anomalies')}
        pressed={signalFilter === 'anomalies'}
        title="Catalog metrics whose latest scan still carries an anomaly signal. The Anomalies page counts open signals across every scope, so its total can be higher."
      />
      <MiniStat
        label="Stale"
        value={
          summary ? (
            <span className={staleCount > 0 ? 'text-warning' : undefined}>
              {formatNumber(staleCount)}
            </span>
          ) : (
            <StatValueSkeleton />
          )
        }
        tone={summary && staleCount > 0 ? 'warning' : 'neutral'}
        onPress={() => onToggleSignalFilter('stale')}
        pressed={signalFilter === 'stale'}
        title="Catalog metrics whose latest bucket is more than three collection intervals old."
      />
    </MiniStatStrip>
  )
}
