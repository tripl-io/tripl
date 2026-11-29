import { useState } from 'react'
import { History, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { OwnerInstructionsButton } from '@/components/OwnerInstructionsButton'
import { formatNumber } from '@/lib/format'
import type { ScanConfig, ScanJob } from '@/types'

export const BACKFILL_DAYS = 30

const dismissKey = (scanId: string) => `tripl.backfillOfferDismissed.${scanId}`

function readDismissed(scanId: string): boolean {
  try {
    return localStorage.getItem(dismissKey(scanId)) === '1'
  } catch {
    return false
  }
}

function writeDismissed(scanId: string) {
  try {
    localStorage.setItem(dismissKey(scanId), '1')
  } catch {
    // Storage blocked: the offer simply comes back on the next visit.
  }
}

/** A replay job carries its chunk plan in the result summary; a scheduled run does not. */
function isReplayJob(job: ScanJob): boolean {
  const summary = job.result_summary
  return summary?.replay_chunks_total != null || summary?.replay_chunk_interval != null
}

/**
 * The first completed read of a scan that can replay, while it has never
 * replayed and nothing is queued or running. `null` means: no offer.
 */
export function firstReadForBackfill(scanConfig: ScanConfig, jobs: ScanJob[]): ScanJob | null {
  if (!scanConfig.time_column || !scanConfig.interval) return null
  if (jobs.some(job => job.status === 'pending' || job.status === 'running')) return null
  if (jobs.some(isReplayJob)) return null
  const completed = jobs.filter(job => job.status === 'completed')
  if (completed.length === 0) return null
  // Jobs come newest first; the offer quotes the oldest completed read.
  return completed[completed.length - 1] ?? null
}

export function ownerBackfillInstructions(scanName: string, pageUrl: string): string {
  return [
    `Could you fill in the last ${BACKFILL_DAYS} days for the scan "${scanName}" in tripl?`,
    '',
    `1. Open ${pageUrl}`,
    '2. Click "Replay a period…" next to Run now.',
    `3. Keep the period it suggests (the last ${BACKFILL_DAYS} days) and click "Replay period".`,
    '',
    'Only a project owner can replay. It re-reads that period from the warehouse and deletes nothing.',
  ].join('\n')
}

/**
 * After the first successful read, offer to fill in the last 30 days through
 * the existing replay, so charts and baselines do not start empty. Replay has
 * no cost estimate, so the offer quotes what the first read actually read.
 */
export function ScanBackfillOffer({
  scanConfig,
  jobs,
  isOwner,
  onReplay,
}: {
  scanConfig: ScanConfig
  jobs: ScanJob[]
  isOwner: boolean
  /** Opens the replay dialog seeded with BACKFILL_DAYS. */
  onReplay: () => void
}) {
  const [dismissed, setDismissed] = useState(() => readDismissed(scanConfig.id))
  const firstRead = firstReadForBackfill(scanConfig, jobs)
  if (dismissed || !firstRead) return null

  const rowsRead = firstRead.result_summary?.query_rows_scanned
  const pageUrl = `${window.location.origin}${window.location.pathname}`

  return (
    <section
      aria-labelledby="backfill-offer-title"
      className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4 sm:flex-row sm:items-start"
    >
      <History className="mt-0.5 size-4 shrink-0 text-fg-secondary" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1">
        <h2 id="backfill-offer-title" className="m-0 text-body font-semibold">
          Fill in the last {BACKFILL_DAYS} days?
        </h2>
        <p className="m-0 text-body-sm text-fg-secondary">
          The first read worked. Charts and baselines start from today unless you replay the last {BACKFILL_DAYS}{' '}
          days from the warehouse.
        </p>
        <p className="m-0 text-body-sm text-fg-secondary">
          tripl has no cost estimate for a replay.{' '}
          {rowsRead != null
            ? `The first read went through ${formatNumber(rowsRead)} rows; a replay reads every interval of the period the same way.`
            : 'A replay reads every interval of the period the way a scheduled run reads one.'}
        </p>
        <div className="flex flex-wrap gap-2 pt-2">
          {isOwner ? (
            <Button type="button" size="sm" onClick={onReplay}>
              Replay the last {BACKFILL_DAYS} days…
            </Button>
          ) : (
            <OwnerInstructionsButton instructions={ownerBackfillInstructions(scanConfig.name, pageUrl)} />
          )}
        </div>
      </div>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label="Dismiss"
        className="self-end sm:self-start"
        onClick={() => {
          writeDismissed(scanConfig.id)
          setDismissed(true)
        }}
      >
        <X className="size-4" aria-hidden="true" />
      </Button>
    </section>
  )
}
