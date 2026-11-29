import type { ScanConfig, ScanJob } from '@/types'

/** How far back the backfill offer replays. */
export const BACKFILL_DAYS = 30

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
