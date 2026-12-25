import type { ComponentProps } from 'react'
import { Link } from 'react-router-dom'
import { ActivityFeed } from '@/components/activity-feed'
import { dataSourceFreshness } from '@/components/data-sources/data-source-freshness-model'
import { ErrorState } from '@/components/error-state'
import { Panel } from '@/components/settings/kit'
import { FreshnessChip } from '@/components/source-freshness/freshness-chip'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import type { DataSource, SourceFreshnessItem } from '@/types'
import { RowsSkeleton } from './OverviewSkeletons'
import { SourceRow } from './SourceRow'

export function OverviewActivityPanel({
  activity,
  isError,
  error,
  isLoading,
  onRetry,
}: {
  activity: ComponentProps<typeof ActivityFeed>['items']
  isError: boolean
  error: unknown
  isLoading: boolean
  onRetry: () => void
}) {
  return (
    <Panel title="Recent activity">
      <div className="p-4">
      {isError && (
        <ErrorState
          title="Activity unavailable"
          error={error}
          onRetry={onRetry}
          compact
        />
      )}
      {!isError && isLoading && (
        <RowsSkeleton rows={3} label="Loading activity…" />
      )}
      {!isError && !isLoading && activity.length === 0 && (
        <div className="text-body-sm text-fg-tertiary">
          No recent activity.
        </div>
      )}
      {/* The rail's own rows, so the feed reads the same with the rail
          open or closed. */}
      {activity.length > 0 && (
        <div className="divide-y border-border-subtle">
          <ActivityFeed items={activity} variant="panel" />
        </div>
      )}
      </div>
    </Panel>
  )
}

export function OverviewSourceHealthPanel({
  slug,
  sourcesCount,
  sortedSources,
  freshnessItems,
  lateScans,
  isError,
  error,
  isLoading,
  onRetry,
}: {
  slug: string | undefined
  sourcesCount: number
  sortedSources: readonly DataSource[]
  freshnessItems: readonly SourceFreshnessItem[]
  lateScans: readonly SourceFreshnessItem[]
  isError: boolean
  error: unknown
  isLoading: boolean
  onRetry: () => void
}) {
  return (
    <Panel title="Source health" className="h-full">
      <div className="p-4">
      {isError && (
        <ErrorState
          title="Data sources unavailable"
          error={error}
          onRetry={onRetry}
          compact
        />
      )}
      {!isError && isLoading && (
        <RowsSkeleton rows={2} label="Loading data sources…" />
      )}
      {!isError && !isLoading && sourcesCount === 0 && (
        <div className="text-body-sm text-fg-tertiary">
          No data sources connected.
        </div>
      )}
      {sourcesCount > 0 && (
        <div className="divide-y border-border-subtle">
          {sortedSources.map((source) => (
            <SourceRow
              key={source.id}
              source={source}
              freshness={dataSourceFreshness(source.id, freshnessItems)}
            />
          ))}
        </div>
      )}
      {/* The scans behind a late source, each opening its scan page: the
          source row says THAT something is late, this says which scan and
          by how much (F16, #269). */}
      {slug && lateScans.length > 0 && (
        <ul aria-label="Late or overdue scans" className="mt-2 space-y-1 border-t pt-2 border-border-subtle">
          {lateScans.map((item) => (
            <li key={item.id} className="flex items-center gap-2 text-body-sm">
              <Link
                to={projectPath(currentOrgSlug(), slug, `/scans/${item.id}`)}
                className="min-w-0 flex-1 truncate no-underline hover:underline text-inherit"
              >
                {item.name}
              </Link>
              <FreshnessChip freshness={item.freshness} name={item.name} className="shrink-0" />
            </li>
          ))}
        </ul>
      )}
      </div>
    </Panel>
  )
}
