import type {
  DryRunKnobs,
  AnomalySettingsDryRunJob,
  AnomalySettingsDryRunSummary,
  DryRunVerdictTally,
} from '@/types'
import { countOf } from '@/lib/plural'

/** The one line that stops the counts being read as alert history. */
export const DRY_RUN_CAVEAT =
  'As of now, for this period; not a count of alerts that were sent.'

/** What saving does to history, so a preview is not read as a re-score. */
export const DRY_RUN_SAVING_NOTE =
  'Saving re-scores only the trailing 30 buckets; older signals stay as they are.'

export const DRY_RUN_STALE_MESSAGE = 'Settings changed since this preview ran. Run it again.'

export const SCOPE_TYPE_LABELS: Record<string, string> = {
  project_total: 'Project total',
  event_type: 'Event types',
  event: 'Events',
  metric: 'Metrics',
}

export function scopeTypeLabel(scopeType: string): string {
  return SCOPE_TYPE_LABELS[scopeType] ?? scopeType
}

/** A run that has stopped moving: its summary and signal list are final. */
export function isFinalStatus(status: AnomalySettingsDryRunJob['status']): boolean {
  return status !== 'pending' && status !== 'running'
}

/** "Last 2 weeks: 182 signals → 64 (121 disappear, 3 appear)". */
export function dryRunHeadline(summary: AnomalySettingsDryRunSummary): string {
  const period = summary.weeks === 1 ? 'Last week' : `Last ${summary.weeks} weeks`
  return `${period}: ${countOf(summary.signals_saved, 'signal', 'signals')} → ${summary.signals_draft} `
    + `(${summary.disappeared} disappear, ${summary.appeared} appear)`
}

/** "Waiting: 2 runs ahead" while queued; null once the run has started. */
export function queueText(job: Pick<AnomalySettingsDryRunJob, 'status' | 'queue_position'>): string | null {
  if (job.status !== 'pending') return null
  if (job.queue_position <= 0) return 'Waiting to start'
  return `Waiting: ${countOf(job.queue_position, 'run', 'runs')} ahead`
}

/** "Scoring 140 of 498 series". */
export function progressText(job: Pick<AnomalySettingsDryRunJob, 'scopes_done' | 'scopes_total'>): string {
  return `Scoring ${job.scopes_done} of ${job.scopes_total} series`
}

/** The amber line for a run that ended before every series was scored; null when complete. */
export function partialText(summary: AnomalySettingsDryRunSummary): string | null {
  if (summary.scopes_unscored <= 0 && !summary.partial_reason) return null
  const scored = `${summary.scopes_scored} of ${summary.scopes_total} series`
  if (summary.partial_reason === 'cancelled') {
    return `Cancelled after scoring ${scored}; counts cover only these.`
  }
  return `Scored ${scored} (the busiest) within the time budget; counts cover only these.`
}

/** "Disappearing: 40 marked false positive, 2 marked real issue, 79 without a verdict." */
export function disappearingVerdictText(tally: DryRunVerdictTally): string {
  const parts: string[] = []
  if (tally.false_positive) parts.push(`${tally.false_positive} marked false positive`)
  if (tally.real_issue) parts.push(`${tally.real_issue} marked real issue`)
  if (tally.expected) parts.push(`${tally.expected} marked expected`)
  if (tally.tracking_bug) parts.push(`${tally.tracking_bug} marked tracking bug`)
  parts.push(`${tally.none} without a verdict`)
  return `Disappearing: ${parts.join(', ')}.`
}

/** Appearing signals were never stored, so a verdict on one is the exception. */
export function appearingVerdictText(tally: DryRunVerdictTally): string {
  const judged = tally.false_positive + tally.real_issue + tally.expected + tally.tracking_bug
  const base = 'Appearing: never stored, so rarely judged'
  return judged > 0 ? `${base} (${judged} already carry a verdict).` : `${base}.`
}

/** Losing a signal somebody marked a real issue is the one count to read twice. */
export function losesRealIssue(summary: AnomalySettingsDryRunSummary): boolean {
  return (summary.verdicts.disappeared?.real_issue ?? 0) > 0
}

export function historyShortText(
  summary: AnomalySettingsDryRunSummary,
  knobs?: { saved: DryRunKnobs; draft: DryRunKnobs },
): string | null {
  const short = summary.history_short ?? []
  if (short.length === 0) return null
  const names = short.map(item => item.scan_config_name).join(', ')
  const head = `Not enough stored history for ${countOf(short.length, 'scan', 'scans')} (${names}). `
  // The two sides skip the same buckets only while they ask for the same history.
  const sameHistory = !knobs
    || (knobs.saved.min_history_buckets === knobs.draft.min_history_buckets
      && knobs.saved.baseline_window_buckets === knobs.draft.baseline_window_buckets)
  return head + (sameHistory
    ? 'Both sides skip the same buckets, so the comparison stays fair, but it covers less of the period.'
    : 'The draft needs a different amount of history than the saved settings, so the two sides score '
      + 'different buckets: part of any difference comes from history depth, not from the detector.')
}
