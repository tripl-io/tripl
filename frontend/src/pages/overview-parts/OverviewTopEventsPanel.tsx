import { Link } from 'react-router-dom'
import type { eventMetricsApi } from '@/api/eventMetrics'
import { ErrorState } from '@/components/error-state'
import { Panel } from '@/components/settings/kit'
import { SERIES_COLORS } from '@/components/ui/chart-format'
import { formatNumber } from '@/lib/format'
import { getMonitoringPath } from '@/lib/monitoring'
import { MiddleTruncatedName } from '../OverviewMiddleName'
import { RowsSkeleton } from './OverviewSkeletons'

type TopEventItem = Awaited<ReturnType<typeof eventMetricsApi.getTopEvents>>[number]

export function OverviewTopEventsPanel({
  slug,
  topEvents,
  maxTopVolume,
  isPending,
  isError,
  error,
  onRetry,
}: {
  slug: string | undefined
  topEvents: TopEventItem[]
  maxTopVolume: number
  isPending: boolean
  isError: boolean
  error: unknown
  onRetry: () => void
}) {
  return (
    <Panel title="Top events · 48h" subtitle="Across every scan in this project.">
      <div className="p-4">
      {isError && (
        <ErrorState
          title="Top events unavailable"
          error={error}
          onRetry={onRetry}
          compact
        />
      )}
      {!isError && isPending && (
        <RowsSkeleton rows={4} label="Loading top events…" />
      )}
      {!isError && !isPending && topEvents.length === 0 && (
        <div className="text-body-sm text-fg-tertiary">
          No event volume in the last 48 hours.
        </div>
      )}
      {topEvents.length > 0 && (
        <div role="list" aria-label="Top events by volume, last 48 hours" className="space-y-1">
          {topEvents.map((e) => {
            // The event's share of the project's volume over the same window.
            // Left out when the total is unknown or zero rather than
            // printed as 0%.
            const share = e.window_total_count > 0 ? e.total_count / e.window_total_count : null
            const shareLabel =
              share == null ? null : formatNumber(share, { style: 'percent', maximumFractionDigits: share < 0.1 ? 1 : 0 })
            const row = (
              <>
                {/* The label column grows with the panel instead of sitting
                    at a fixed 10rem. Event names share long prefixes
                    (`feature_flag:flag_use:app` vs `…:growthbook`), so a fixed
                    column truncated the top rows to one identical string and
                    the ranking became unreadable. Capped
                    narrower so the bar starts near the names rather than mid
                    card, and on a phone the name sits above its bar instead
                    of being squeezed beside it. Sans: a display name
                    is not code. */}
                <MiddleTruncatedName
                  name={e.name}
                  className="w-full text-body-sm sm:w-[min(40%,16rem)] sm:shrink-0"
                />
                <span className="flex min-w-0 flex-1 items-center gap-3">
                  <span
                    aria-hidden="true"
                    className="relative h-2 flex-1 overflow-hidden rounded-full bg-surface-active"
                  >
                    <span
                      className="absolute inset-y-0 left-0 rounded-full"
                      style={{
                        width: `${maxTopVolume > 0 ? (e.total_count / maxTopVolume) * 100 : 0}%`,
                        background: SERIES_COLORS[0],
                      }}
                    />
                  </span>
                  {/* The counts are the data: body ink, not the faintest
                      text on the card. */}
                  <span className="tnum w-20 shrink-0 text-right text-caption text-fg">
                    {formatNumber(e.total_count)}
                  </span>
                  {shareLabel && (
                    <span
                      className="tnum w-10 shrink-0 text-right text-caption text-fg-tertiary"
                      title="Share of the project's volume in the same window"
                    >
                      {shareLabel}
                    </span>
                  )}
                </span>
              </>
            )
            const rowClass = 'flex flex-wrap items-center gap-x-3 gap-y-0.5 rounded-sm py-0.5 sm:flex-nowrap'
            return (
              <div
                key={e.event_id}
                role="listitem"
                aria-label={`${e.name}: ${formatNumber(e.total_count)} events${shareLabel ? `, ${shareLabel} of the total` : ''}`}
              >
                {/* Each row opens the event's own monitoring page. */}
                {slug ? (
                  <Link
                    to={getMonitoringPath(slug, { scope_type: 'event', scope_ref: e.event_id })}
                    className={`${rowClass} no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit`}
                  >
                    {row}
                  </Link>
                ) : (
                  <div className={rowClass}>{row}</div>
                )}
              </div>
            )
          })}
        </div>
      )}
      </div>
    </Panel>
  )
}
