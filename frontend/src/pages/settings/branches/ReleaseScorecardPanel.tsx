import { useQuery } from '@tanstack/react-query'

import { releasesApi } from '@/api/releases'
import { EmptyState } from '@/components/empty-state'
import { Chip } from '@/components/primitives/chip'
import { Panel } from '@/components/settings/kit'
import { Skeleton } from '@/components/ui/skeleton'
import { formatRelativeTime } from '@/lib/datetime'
import { releaseScorecardKey } from '@/lib/queryKeys'
import type { PlanBranchSummary, ReleaseScorecard, ReleaseScorecardEvent } from '@/types'
import {
  cellVerdict,
  codeLocationText,
  eventLabel,
  RELEASE_STATUS_LABEL,
  RELEASE_STATUS_TONE,
  scopeKnown,
  sortEvents,
  totalsSummary,
  VERDICT_HINT,
  VERDICT_LABEL,
  VERDICT_TONE,
} from './releaseScorecardModel'

/**
 * How the version this branch ships in is doing, from stored scan data.
 *
 * Asked only when the branch declares a target version, so a branch without one
 * makes no request. Contract notes are open findings that may predate the release,
 * not proof the release caused them.
 */
export function ReleaseScorecardPanel({
  slug,
  branch,
}: {
  slug: string
  branch: PlanBranchSummary
}) {
  const version = branch.target_version?.trim() || null
  const { data, isPending, isError } = useQuery({
    queryKey: releaseScorecardKey(slug, version ?? '', branch.id),
    queryFn: ({ signal }) => releasesApi.scorecard(slug, version ?? '', branch.id, signal),
    enabled: version !== null && branch.status !== 'closed',
  })

  if (version === null || branch.status === 'closed') return null

  return (
    <Panel
      title="Release scorecard"
      subtitle={`version ${version}`}
      right={
        data ? (
          <Chip tone={RELEASE_STATUS_TONE[data.status]} size="xs">
            {RELEASE_STATUS_LABEL[data.status]}
          </Chip>
        ) : null
      }
    >
      {isPending ? (
        <div className="flex flex-col gap-2 px-4 py-3" role="status" aria-label="Loading scorecard">
          <Skeleton className="h-4 w-1/2" />
          <Skeleton className="h-4 w-2/3" />
        </div>
      ) : isError ? (
        <p className="px-4 py-3 text-body-sm text-[var(--danger)]" role="alert">
          The scorecard could not be loaded.
        </p>
      ) : (
        <ScorecardBody data={data} merged={branch.status === 'merged'} />
      )}
    </Panel>
  )
}

function ScorecardBody({ data, merged }: { data: ReleaseScorecard; merged: boolean }) {
  const known = scopeKnown(data)
  return (
    <div className="flex flex-col gap-3 px-4 py-3 text-caption">
      {data.warnings.length > 0 ? (
        <ul className="flex flex-col gap-1 text-fg-secondary">
          {data.warnings.map((w) => (
            <li key={w.code}>{w.message}</li>
          ))}
        </ul>
      ) : null}

      {data.scans.length > 0 ? (
        <ul aria-label="Scans" className="flex flex-col gap-1">
          {data.scans.map((scan) => (
            <li key={scan.scan_config_id} className="flex flex-wrap items-center gap-2">
              <span className="text-fg">{scan.scan_name}</span>
              <Chip tone={RELEASE_STATUS_TONE[scan.status]} size="xs">
                {RELEASE_STATUS_LABEL[scan.status]}
              </Chip>
              {scan.live_since ? (
                <span className="text-fg-tertiary">
                  live since {formatRelativeTime(scan.live_since)}
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}

      {!merged ? (
        <p className="text-fg-tertiary">Events are listed once this branch merges.</p>
      ) : !known ? (
        <p className="text-fg-tertiary">The event list for this branch is unknown.</p>
      ) : data.events.length === 0 ? (
        <EmptyState size="sm" headingLevel={3} title="This merge changed no events" />
      ) : (
        <>
          <p className="text-fg-secondary">{totalsSummary(data.totals)}</p>
          <ul aria-label="Events" className="flex flex-col divide-y divide-border-subtle">
            {sortEvents(data.events).map((event) => (
              <EventRow key={event.event_id} event={event} data={data} />
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

function EventRow({ event, data }: { event: ReleaseScorecardEvent; data: ReleaseScorecard }) {
  const code = codeLocationText(event)
  return (
    <li className="flex flex-col gap-1 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="mono text-fg">{eventLabel(event)}</span>
        {event.deleted ? (
          <span className="text-fg-tertiary">removed from the plan since merge</span>
        ) : (
          data.scans.map((scan) => {
            const verdict = cellVerdict(event, scan)
            return (
              <Chip
                key={scan.scan_config_id}
                tone={VERDICT_TONE[verdict]}
                size="xs"
                title={VERDICT_HINT[verdict]}
              >
                {data.scans.length > 1 ? `${scan.scan_name}: ` : ''}
                {VERDICT_LABEL[verdict]}
              </Chip>
            )
          })
        )}
      </div>
      {code ? <p className="mono text-fg-tertiary">In code: {code}</p> : null}
      {event.contract && event.contract.length > 0 ? (
        <ul className="text-fg-secondary">
          {event.contract.map((signal, i) => (
            <li key={`${signal.kind}-${i}`}>Open finding: {signal.summary}</li>
          ))}
        </ul>
      ) : null}
    </li>
  )
}
