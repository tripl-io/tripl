import type { AlertDeliveryItem } from '@/types'
import { formatDate, formatDateTime } from '@/lib/datetime'
import { countOf } from '@/lib/plural'

type ItemHistory = Pick<AlertDeliveryItem, 'group_prior_deliveries' | 'group_first_delivered_at'>
type ItemVerdict = Pick<AlertDeliveryItem, 'still_flagged' | 'detected_at'>

/**
 * "Recurring: 34 earlier deliveries since Aug 8, 2026", or null for an
 * incident delivered here for the first time (or a row from before the
 * history was recorded).
 *
 * The same fact the digest line carries as "recurring: …", counted when the
 * item was sent, so the row and the message it describes agree.
 */
export function recurrenceNote(item: ItemHistory): string | null {
  const prior = item.group_prior_deliveries ?? 0
  if (prior <= 0) return null
  const since = item.group_first_delivered_at ? formatDate(item.group_first_delivered_at) : ''
  const count = countOf(prior, 'earlier delivery', 'earlier deliveries')
  return since ? `Recurring: ${count} since ${since}` : `Recurring: ${count}`
}

/**
 * The warning a delivered row needs once the anomaly series has been
 * re-scored and no longer flags its bucket, or null while it still does (or
 * when the API cannot tell).
 *
 * The row's numbers stay what was delivered; this says why the chart behind
 * the link may show the same bucket unmarked.
 */
export function rescoreNote(item: ItemVerdict, deliveredAt: string): string | null {
  if (item.still_flagged !== false) return null
  const when = formatDateTime(item.detected_at ?? deliveredAt)
  const delivered = when ? `Delivered as an anomaly at ${when}` : 'Delivered as an anomaly'
  return `${delivered}; a later re-score no longer flags this bucket.`
}
