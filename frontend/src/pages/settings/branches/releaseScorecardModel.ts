import type { ChipTone } from '@/components/primitives/chip'
import type { ReleaseScanStatus, ReleaseScorecard, ReleaseScorecardEvent } from '@/types'
import { countOf } from '@/lib/plural'

export type ReleaseStatus = ReleaseScorecard['status']
export type EventVerdict = ReleaseScorecardEvent['verdict']

export const RELEASE_STATUS_LABEL: Record<ReleaseStatus, string> = {
  not_seen: 'Not seen yet',
  rolling_out: 'Rolling out',
  live: 'Live',
  prerelease: 'Test build',
}

export const RELEASE_STATUS_TONE: Record<ReleaseStatus, ChipTone> = {
  not_seen: 'neutral',
  rolling_out: 'info',
  live: 'success',
  prerelease: 'neutral',
}

export const VERDICT_LABEL: Record<EventVerdict, string> = {
  arrived: 'Arrived',
  arrived_late: 'Arrived late',
  too_early: 'Too early to tell',
  missing: 'Missing',
  not_in_scan: 'Not in this scan',
  unknown: 'Unknown',
}

export const VERDICT_TONE: Record<EventVerdict, ChipTone> = {
  arrived: 'success',
  arrived_late: 'warning',
  too_early: 'neutral',
  missing: 'danger',
  not_in_scan: 'neutral',
  unknown: 'neutral',
}

/** What a verdict means, for a tooltip; the wording the docs use. */
export const VERDICT_HINT: Record<EventVerdict, string> = {
  arrived: 'Seen in the target version.',
  arrived_late: 'Not seen in the target version, but seen first in a later one.',
  too_early:
    'The release is not live yet, or went live less than 24 hours ago by the scan’s newest data.',
  missing: 'The release has been live for at least 24 hours and the event has no count in it.',
  not_in_scan: 'This scan counts a different event type.',
  unknown: 'No scan records an app version, or the event was removed since the merge.',
}

/** Worst first: the order the rows are listed in and the summary reads in. */
const VERDICT_ORDER: EventVerdict[] = [
  'missing',
  'arrived_late',
  'too_early',
  'arrived',
  'not_in_scan',
  'unknown',
]

export function sortEvents(events: ReleaseScorecardEvent[]): ReleaseScorecardEvent[] {
  const rank = (e: ReleaseScorecardEvent) => VERDICT_ORDER.indexOf(e.verdict)
  return [...events].sort(
    (a, b) => rank(a) - rank(b) || (a.name ?? '').localeCompare(b.name ?? ''),
  )
}

/** One line over the list: "3 events: 2 arrived, 1 missing". */
export function totalsSummary(totals: ReleaseScorecard['totals']): string {
  const parts: string[] = []
  const add = (n: number, label: string) => {
    if (n > 0) parts.push(`${n} ${label}`)
  }
  add(totals.arrived, 'arrived')
  add(totals.arrived_late, 'arrived late')
  add(totals.too_early, 'too early')
  add(totals.missing, 'missing')
  add(totals.not_in_scan, 'not in scan')
  add(totals.unknown, 'unknown')
  const head = countOf(totals.events, 'event', 'events')
  return parts.length > 0 ? `${head}: ${parts.join(', ')}` : head
}

/** The event's display name; a removed event keeps the name from the merge. */
export function eventLabel(event: ReleaseScorecardEvent): string {
  const name = event.name ?? 'Unnamed event'
  return event.event_type_name ? `${event.event_type_name}:${name}` : name
}

/** "file.ts:12" for the first code location, or null. */
export function codeLocationText(event: ReleaseScorecardEvent): string | null {
  const first = event.in_code?.[0]
  return first ? `${first.path}:${first.line}` : null
}

/** The cell for one scan; a scan the event has no cell for reads as unknown. */
export function cellVerdict(event: ReleaseScorecardEvent, scan: ReleaseScanStatus): EventVerdict {
  return event.cells.find((c) => c.scan_config_id === scan.scan_config_id)?.verdict ?? 'unknown'
}

/** True when the list can say which events the branch shipped. */
export function scopeKnown(scorecard: ReleaseScorecard): boolean {
  return scorecard.branches.length === 0 || scorecard.branches.every((b) => b.scope_known)
}
