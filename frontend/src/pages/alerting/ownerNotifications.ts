import type { AskedOwner, MetricScopeType, SignalOwnerRef } from '@/types'
import { pluralize } from '@/lib/plural'

/**
 * Pure owner-routing wording shared by the incident card, the signal card, and
 * the delivery detail. Kept out of the component file so react-refresh sees
 * components only there.
 */

/**
 * Whose owners an alert names: a catalog metric's own owner, or, for anything
 * about an event or an event type (drift, release and lifecycle signals
 * included), that event type's owners.
 */
export type OwnerSource = 'metric' | 'event_type'

export function ownerSourceOf(scopeType: MetricScopeType): OwnerSource {
  return scopeType === 'metric' ? 'metric' : 'event_type'
}

/**
 * "Event type owners: @anna, @oleg" ("Event type owner: @anna" for one), or
 * "Owner: @anna" for a metric; null when there is nobody to name.
 */
export function ownersLabel(
  owners: readonly SignalOwnerRef[] | null | undefined,
  source: OwnerSource,
): string | null {
  if (!owners || owners.length === 0) return null
  const noun = source === 'metric' ? 'Owner' : 'Event type owner'
  return `${pluralize(owners.length, noun, `${noun}s`)}: ${owners.map(owner => `@${owner.name}`).join(', ')}`
}

/**
 * One sentence for what a "Notify owners now" click did.
 */
export function notifyOwnersResultSummary(rows: readonly AskedOwner[]): string {
  if (rows.length === 0) return 'No owners to notify.'
  const told = rows.filter(row => row.told).map(row => row.name)
  const notTold = rows.filter(row => !row.told)
  const parts: string[] = []
  if (told.length > 0) parts.push(`Told ${told.join(', ')}.`)
  if (notTold.length > 0) {
    parts.push(
      `Not told: ${notTold
        .map(row => (row.reason?.trim() ? `${row.name} (${row.reason.trim()})` : row.name))
        .join(', ')}.`,
    )
  }
  return parts.join(' ')
}
