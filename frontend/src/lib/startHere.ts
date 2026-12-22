/**
 * The "Start here" actions on Home: up to three things worth doing now,
 * worst first, each with one line of why. Pure so the order is testable and
 * the page only renders what this returns.
 *
 * Order is by what costs the most if left: a source that stopped delivering
 * (everything below it goes stale), then a broken destination or failing scan
 * (incidents fire and nobody hears them), then incidents nobody triaged, then
 * sharp deviations, then the review queue.
 */

import { formatIncidentCount } from '@/lib/alertStatus'
import { countOf } from '@/lib/plural'

/** The slice of an inbox incident the picker reads (structurally an `AlertInboxGroup`). */
export interface IncidentCandidate {
  correlation_group_id: string
  direction: 'spike' | 'drop'
  actual_count: number
  expected_count: number
  latest_delivery_at: string
  scope_names: string[]
  scope_ref: string
}

/** How recent an incident must be to be the one Home points at. */
export const TOP_INCIDENT_WINDOW_MS = 7 * 24 * 60 * 60 * 1000

/**
 * The one open incident Home sends a reader to. The rule: among incidents that
 * fired in the last 7 days (all of them when none did), the largest absolute
 * change from the expected count, so a high-volume event dropping to zero
 * outranks a small one; ties go to the newest. Null when there is none.
 */
export function pickTopIncident<T extends IncidentCandidate>(
  incidents: readonly T[] | undefined,
  now: number = Date.now(),
): T | null {
  if (!incidents || incidents.length === 0) return null
  const fired = (i: T) => Date.parse(i.latest_delivery_at) || 0
  const recent = incidents.filter((i) => now - fired(i) <= TOP_INCIDENT_WINDOW_MS)
  const pool = recent.length > 0 ? recent : incidents
  const delta = (i: T) => Math.abs(i.expected_count - i.actual_count)
  return pool.reduce((best, i) =>
    delta(i) > delta(best) || (delta(i) === delta(best) && fired(i) > fired(best)) ? i : best,
  )
}

export interface StartHereInput {
  /**
   * Failing or stale sources, already scoped to this project. `failed` is a
   * failed last test; otherwise the source was not seen working (tested or
   * scanned) since `lastSeenAt`, epoch ms, null when never.
   */
  attentionSources: ReadonlyArray<{
    id: string
    name: string
    failed?: boolean
    lastSeenAt?: number | null
  }>
  failingScans: number
  failingDestinations: number
  openIncidents: number
  /** The incident to open first (see `pickTopIncident`); null while unknown. */
  topIncident?: IncidentCandidate | null
  /** How many incidents `topIncident` was picked from (the page fetches a window, not all). */
  incidentsChecked?: number
  /** True while the incident list is still loading: the row shows a placeholder, not a guess. */
  incidentsLoading?: boolean
  /** Clock for the "recent" test; tests pin it. */
  now?: number
  /** Significant deviations, the figure the "Significant signals" tile shows. */
  significantSignals: number
  reviewCount: number
}

export interface StartHereAction {
  id: 'source' | 'scans' | 'destinations' | 'incidents' | 'signals' | 'review'
  label: string
  why: string
  /** A second, wider link shown beside the action (the whole queue). */
  secondary?: { label: string; target: StartHereAction['target'] }
  /** The row's text is still loading; render a placeholder and no link. */
  pending?: boolean
  /** Route key resolved by the caller, so this file knows no URLs. */
  target:
    | { kind: 'source'; sourceId: string }
    | { kind: 'sources' }
    | { kind: 'scans' }
    | { kind: 'alerting' }
    | { kind: 'incident'; incidentId: string }
    | { kind: 'anomalies' }
    | { kind: 'review' }
}

export const START_HERE_MAX = 3

const DAY_MS = 24 * 60 * 60 * 1000

/** Plain words for why sources are on the list: the last test failed, or nothing has seen them working. */
function sourceWhy(sources: StartHereInput['attentionSources'], now: number): string {
  const [first] = sources
  const many = sources.length > 1
  const next = many
    ? 'Source health below lists each one, the ones that need attention first.'
    : 'Source health below shows its status.'
  if (sources.some((source) => source.failed)) {
    const failed = sources.filter((source) => source.failed).length
    const lead =
      failed === 1 && !many
        ? 'The last test of this data source failed.'
        : failed === sources.length
          ? 'The last test of each of these data sources failed.'
          : `The last test failed for ${countOf(failed, 'data source', 'data sources')}.`
    return `${lead} ${next}`
  }
  const days =
    first?.lastSeenAt == null ? null : Math.max(1, Math.floor((now - first.lastSeenAt) / DAY_MS))
  const since =
    !many && days !== null
      ? `It has not been tested or scanned for ${countOf(days, 'day', 'days')}.`
      : many
        ? 'These have not been tested or scanned recently.'
        : 'It has not been tested or scanned recently.'
  return `${since} ${next}`
}

export function buildStartHere(input: StartHereInput): StartHereAction[] {
  const actions: StartHereAction[] = []
  const [firstSource] = input.attentionSources
  if (firstSource) {
    const many = input.attentionSources.length > 1
    actions.push({
      id: 'source',
      label: many
        ? `Check ${countOf(input.attentionSources.length, 'data source', 'data sources')}`
        : `Check data source ${firstSource.name}`,
      why: sourceWhy(input.attentionSources, input.now ?? Date.now()),
      target: many ? { kind: 'sources' } : { kind: 'source', sourceId: firstSource.id },
    })
  }
  if (input.failingScans > 0) {
    actions.push({
      id: 'scans',
      label: `Fix ${countOf(input.failingScans, 'failing scan', 'failing scans')}`,
      why: 'A scan that fails reads no new events, so nothing after it is monitored.',
      target: { kind: 'scans' },
    })
  } else if (input.failingDestinations > 0) {
    actions.push({
      id: 'destinations',
      label: `Fix ${countOf(input.failingDestinations, 'broken destination', 'broken destinations')}`,
      why: 'Incidents fire but the message does not reach anyone.',
      target: { kind: 'alerting' },
    })
  }
  const top = input.topIncident
  if (input.openIncidents > 0 && input.incidentsLoading && !top) {
    actions.push({
      id: 'incidents',
      label: `Triage ${countOf(input.openIncidents, 'open incident', 'open incidents')}`,
      why: '',
      pending: true,
      target: { kind: 'alerting' },
    })
  } else if (input.openIncidents > 0 && top) {
    const name = top.scope_names[0] ?? top.scope_ref
    const change =
      top.direction === 'drop'
        ? top.actual_count === 0
          ? 'dropped to zero'
          : 'dropped'
        : 'spiked'
    const checked = input.incidentsChecked ?? input.openIncidents
    const recent =
      (input.now ?? Date.now()) - (Date.parse(top.latest_delivery_at) || 0) <= TOP_INCIDENT_WINDOW_MS
    const among =
      checked >= input.openIncidents
        ? countOf(input.openIncidents, 'open incident', 'open incidents')
        : `the ${checked} newest of ${countOf(input.openIncidents, 'open incident', 'open incidents')}`
    actions.push({
      id: 'incidents',
      label: `Look into ${name}: ${change}`,
      why: `The largest ${recent ? 'recent ' : ''}change among ${among}: expected ${formatIncidentCount(top.expected_count)}, saw ${formatIncidentCount(top.actual_count)}.`,
      target: { kind: 'incident', incidentId: top.correlation_group_id },
      secondary: {
        label: `All ${countOf(input.openIncidents, 'open incident', 'open incidents')}`,
        target: { kind: 'alerting' },
      },
    })
  } else if (input.openIncidents > 0) {
    actions.push({
      id: 'incidents',
      label: `Triage ${countOf(input.openIncidents, 'open incident', 'open incidents')}`,
      why: 'Problems an alert rule found that nobody has acted on yet.',
      target: { kind: 'alerting' },
    })
  }
  if (input.significantSignals > 0) {
    actions.push({
      id: 'signals',
      label: `Look at ${countOf(input.significantSignals, 'significant deviation', 'significant deviations')}`,
      why: 'Events whose volume or shape moved sharply, found whether or not a rule covers them.',
      target: { kind: 'anomalies' },
    })
  }
  if (input.reviewCount > 0) {
    actions.push({
      id: 'review',
      label: `Review ${countOf(input.reviewCount, 'event', 'events')}`,
      why: 'Scans found them and they wait for you to accept them into the tracking plan.',
      target: { kind: 'review' },
    })
  }
  return actions.slice(0, START_HERE_MAX)
}
