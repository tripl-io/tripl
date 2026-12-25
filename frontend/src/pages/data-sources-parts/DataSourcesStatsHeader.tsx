import type { DataSource } from '@/types'
import { Button } from '@/components/ui/button'
import { StatValueSkeleton } from '@/components/states'
import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import { Plus } from 'lucide-react'
import { isHealthCheckStale } from './dataSourceFormHelpers'

export function DataSourcesStatsHeader({
  dataSources,
  statsPending,
  canAddConnection,
  onAdd,
}: {
  dataSources: DataSource[]
  statsPending: boolean
  canAddConnection: boolean
  onAdd: () => void
}) {
  const healthyCount = dataSources.filter(
    (ds) => ds.last_test_status === 'success' && !isHealthCheckStale(ds),
  ).length
  // A stale "healthy" check renders amber on its card, so it counts here too;
  // the header read "Warnings 0" above amber cards.
  const warningCount = dataSources.filter(
    (ds) => ds.last_test_status === 'failed' || isHealthCheckStale(ds),
  ).length

  return (
    /* Compact stats header (page title comes from the Settings tab bar).
       It wraps, and is never right-aligned: a non-wrapping `justify-end` row
       overflowed off the LEFT edge at 375px, where nothing can scroll to it,
       and "Data sources" read as "TIONS". */
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
      {/* Full width on a phone, as page stats are under a PageHeader, so
          "New data source" always wraps under the strip rather than beside
          whichever stat happened to fit. */}
      <MiniStatStrip boxed className="max-sm:w-full">
        {/* Pending values are a skeleton with no tone (#237). */}
        <MiniStat
          label="Data sources"
          value={statsPending ? <StatValueSkeleton /> : String(dataSources.length)}
        />
        <MiniStat
          label="Healthy"
          value={statsPending ? <StatValueSkeleton /> : String(healthyCount)}
          // No "up" delta: it read "Healthy 2 · up", a trend the page never
          // measured.
          tone={statsPending || healthyCount === 0 ? undefined : 'success'}
          pulse={!statsPending && healthyCount > 0}
        />
        <MiniStat
          label="Warnings"
          value={statsPending ? <StatValueSkeleton /> : String(warningCount)}
          // Amber, not red: a stale check is "re-test to confirm", and red above
          // scans that all succeed read as an outage.
          tone={!statsPending && warningCount > 0 ? 'warning' : 'neutral'}
        />
      </MiniStatStrip>
      {canAddConnection && (
        // Marked for the `c` shortcut, which otherwise looks for "New …".
        <Button onClick={onAdd} size="sm" className="max-sm:h-10" data-create-action="">
          <Plus className="h-3.5 w-3.5" />
          New data source
        </Button>
      )}
    </div>
  )
}
