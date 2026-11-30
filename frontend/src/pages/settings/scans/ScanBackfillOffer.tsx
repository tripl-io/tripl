import { useState } from 'react'
import { History, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { OwnerInstructionsButton } from '@/components/OwnerInstructionsButton'
import { formatNumber } from '@/lib/format'
import type { ScanConfig, ScanJob } from '@/types'
import { BACKFILL_DAYS, firstReadForBackfill, firstReadReach, ownerBackfillInstructions } from './scanBackfill'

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

/**
 * After a new scan's first successful read, offer to fill in the last 30 days
 * through the existing replay when that read reached back less than that.
 * Replay has no cost estimate, so the offer quotes what the first read read.
 */
export function ScanBackfillOffer({
  scanConfig,
  jobs,
  isOwner,
  isDemo,
  onReplay,
}: {
  scanConfig: ScanConfig
  jobs: ScanJob[]
  isOwner: boolean
  /** A demo project's history is generated in full, so it has nothing to fill in. */
  isDemo: boolean
  /** Opens the replay dialog seeded with BACKFILL_DAYS. */
  onReplay: () => void
}) {
  const [dismissed, setDismissed] = useState(() => readDismissed(scanConfig.id))
  const firstRead = firstReadForBackfill(scanConfig, jobs)
  if (isDemo || dismissed || !firstRead) return null

  const rowsRead = firstRead.result_summary?.query_rows_scanned
  const pageUrl = `${window.location.origin}${window.location.pathname}`

  return (
    <section
      aria-labelledby="backfill-offer-title"
      className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4 sm:flex-row sm:items-start"
    >
      <History className="mt-0.5 size-4 shrink-0 text-fg-secondary" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1">
        <h2 id="backfill-offer-title" className="text-body font-semibold">
          Fill in the last {BACKFILL_DAYS} days?
        </h2>
        <p className="text-body-sm text-fg-secondary">
          The first read worked and went back {firstReadReach(scanConfig)}. Replay the last {BACKFILL_DAYS} days
          to give charts and baselines a longer history.
        </p>
        <p className="text-body-sm text-fg-secondary">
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
