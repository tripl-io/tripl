import type { ScanConfig, ScanJob } from '@/types'

/** How far back the backfill offer replays. */
export const BACKFILL_DAYS = 30

/**
 * The jobs endpoint returns the newest 50 by default. A shorter list is the
 * scan's whole history, so its oldest completed job really is the first read;
 * a full page is not, and an established scan gets no offer.
 */
export const JOBS_PAGE_SIZE = 50

/**
 * How far back a scan's first scheduled read reaches: 30 intervals
 * (the worker's SCHEDULED_BACKFILL_BUCKETS). The offer only appears when
 * that is shorter than the backfill.
 */
const FIRST_READ_REACH: Record<string, { hours: number; label: string }> = {
  '15m': { hours: 7.5, label: '7.5 hours' },
  '1h': { hours: 30, label: '30 hours' },
  '6h': { hours: 180, label: '7.5 days' },
  '1d': { hours: 720, label: '30 days' },
  '1w': { hours: 5040, label: '30 weeks' },
}

/** What the first read already covered, when it is shorter than the backfill. */
export function firstReadReach(scanConfig: ScanConfig): string | null {
  const reach = scanConfig.interval ? FIRST_READ_REACH[scanConfig.interval] : undefined
  if (!reach || reach.hours >= BACKFILL_DAYS * 24) return null
  return reach.label
}

/** A replay job carries its chunk plan in the result summary; a scheduled run does not. */
function isReplayJob(job: ScanJob): boolean {
  const summary = job.result_summary
  return summary?.replay_chunks_total != null || summary?.replay_chunk_interval != null
}

/**
 * The first completed read of a new scan that can replay, while its whole
 * history is in `jobs`, it has never replayed, its first read reached back less
 * than the backfill, and nothing is queued or running. `null` means: no offer.
 */
export function firstReadForBackfill(scanConfig: ScanConfig, jobs: ScanJob[]): ScanJob | null {
  if (!scanConfig.time_column || !firstReadReach(scanConfig)) return null
  if (jobs.length >= JOBS_PAGE_SIZE) return null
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
    'Only a project owner can replay. It re-reads that period from the warehouse and rewrites its metric points. Nothing is deleted from the tracking plan.',
  ].join('\n')
}
