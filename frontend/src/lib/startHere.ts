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

import { countOf } from '@/lib/plural'

export interface StartHereInput {
  /** Failing or stale sources, already scoped to this project. */
  attentionSources: ReadonlyArray<{ id: string; name: string }>
  failingScans: number
  failingDestinations: number
  openIncidents: number
  /** Significant deviations, the figure the "Significant signals" tile shows. */
  significantSignals: number
  reviewCount: number
}

export interface StartHereAction {
  id: 'source' | 'scans' | 'destinations' | 'incidents' | 'signals' | 'review'
  label: string
  why: string
  /** Route key resolved by the caller, so this file knows no URLs. */
  target:
    | { kind: 'source'; sourceId: string }
    | { kind: 'sources' }
    | { kind: 'scans' }
    | { kind: 'alerting' }
    | { kind: 'anomalies' }
    | { kind: 'review' }
}

export const START_HERE_MAX = 3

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
      why: `It is failing or has not been checked recently, so what Home shows may be out of date. ${
        many
          ? 'Source health below lists each one, the ones that need attention first.'
          : 'Source health below shows its status.'
      }`,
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
  if (input.openIncidents > 0) {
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
