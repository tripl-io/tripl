import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { reconciliationApi } from '@/api/reconciliation'
import { scansApi } from '@/api/scans'
import { Panel } from '@/components/settings/kit'
import { Skeleton } from '@/components/ui/skeleton'
import { HiddenPlaceholdersNote } from '@/components/HiddenPlaceholdersNote'
import { DEAD_EVENT_DAYS, splitDeadEvents } from '@/lib/coverage'
import { formatNumber } from '@/lib/format'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { deadEventsKey, scanJobsKey, scansKey, shadowEventsPreviewKey } from '@/lib/queryKeys'
import { useIsOwner } from '@/lib/permissions'
import { BUCKET_ROWS } from './OverviewBuckets'
import { ReplayDialog } from './settings/scans/ReplayDialog'
import { ScanBackfillOffer } from './settings/scans/ScanBackfillOffer'
import { BACKFILL_DAYS, JOBS_PAGE_SIZE } from './settings/scans/scanBackfill'

function Count({
  value,
  pending,
  error,
  note,
  children,
}: {
  value: number | undefined
  pending: boolean
  error: boolean
  /** What the count leaves out, said under it. */
  note?: ReactNode
  children: string
}) {
  return (
    <div className="px-4 py-3">
      <div className="tnum text-title font-semibold">
        {pending ? (
          <Skeleton className="h-6 w-10" />
        ) : error ? (
          <span className="text-body-sm font-normal text-fg-tertiary">Could not load this count.</span>
        ) : value === undefined ? (
          '–'
        ) : (
          formatNumber(value)
        )}
      </div>
      <div className="text-body-sm text-fg-secondary">{children}</div>
      {note}
    </div>
  )
}

/**
 * Home right after a first scan: how many documented events never arrived and
 * how many arrive undocumented, with the way to the Reconciliation page, and
 * the existing 30-day backfill offer for the scan that just ran. It reads the
 * same queries as "What disagrees" below it (one cache entry each), and the
 * offer decides for itself, as on the scan page, whether it has anything to say.
 */
export function OverviewFirstScan({
  slug,
  branchId,
  scanConfigId,
}: {
  slug: string
  branchId: string | null
  /** The scan whose job finished last, from the project summary. */
  scanConfigId: string | null
}) {
  const isOwner = useIsOwner()
  const [replayOpen, setReplayOpen] = useState(false)
  const reconciliationPath = projectPath(currentOrgSlug(), slug, '/reconciliation')
  const shadowQuery = useQuery({
    queryKey: shadowEventsPreviewKey(slug, branchId, BUCKET_ROWS),
    queryFn: () =>
      reconciliationApi.shadowEvents(slug, { status: 'new', limit: BUCKET_ROWS }, branchId),
    staleTime: 60_000,
  })
  const deadQuery = useQuery({
    queryKey: deadEventsKey(slug, DEAD_EVENT_DAYS),
    queryFn: () => reconciliationApi.deadEvents(slug, DEAD_EVENT_DAYS),
    staleTime: 60_000,
  })
  const scansQuery = useQuery({
    queryKey: scansKey(slug),
    queryFn: () => scansApi.list(slug),
    enabled: !!scanConfigId,
  })
  const dead = deadQuery.data ? splitDeadEvents(deadQuery.data) : undefined
  const scanConfig = scansQuery.data?.find((scan) => scan.id === scanConfigId)
  const jobsQuery = useQuery({
    queryKey: scanJobsKey(slug, scanConfigId ?? ''),
    queryFn: () => scansApi.listJobs(slug, scanConfigId ?? '', { limit: JOBS_PAGE_SIZE }),
    enabled: !!scanConfig,
  })

  return (
    <div className="space-y-3">
      <Panel
        title="Your first scan"
        subtitle="Where your tracking plan and your warehouse disagree."
        right={
          <Link to={reconciliationPath} className="text-body-sm">
            Open reconciliation
          </Link>
        }
      >
        <div className="grid grid-cols-1 divide-y border-border-subtle sm:grid-cols-2 sm:divide-x sm:divide-y-0">
          <Count
            value={dead?.shown}
            pending={deadQuery.isPending}
            error={deadQuery.isError}
            note={
              <HiddenPlaceholdersNote
                count={dead?.hiddenPlaceholders ?? 0}
                reconciliationPath={reconciliationPath}
              />
            }
          >
            documented events missing from your warehouse
          </Count>
          <Count value={shadowQuery.data?.total} pending={shadowQuery.isPending} error={shadowQuery.isError}>
            events arriving that are not documented
          </Count>
        </div>
      </Panel>
      {scanConfig && jobsQuery.data && (
        <>
          <ScanBackfillOffer
            scanConfig={scanConfig}
            jobs={jobsQuery.data}
            isOwner={isOwner}
            // The block is never shown in a demo project.
            isDemo={false}
            onReplay={() => setReplayOpen(true)}
          />
          {replayOpen && (
            <ReplayDialog
              slug={slug}
              scanConfig={scanConfig}
              open={replayOpen}
              onOpenChange={setReplayOpen}
              days={BACKFILL_DAYS}
            />
          )}
        </>
      )}
    </div>
  )
}
