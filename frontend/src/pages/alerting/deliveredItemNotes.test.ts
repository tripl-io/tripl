import { describe, expect, it } from 'vitest'
import { formatDate, formatDateTime } from '@/lib/datetime'
import { recurrenceNote, rescoreNote } from './deliveredItemNotes'

describe('recurrenceNote', () => {
  it('says how often and since when an incident was delivered before', () => {
    const first = '2026-08-08T07:00:00Z'
    expect(
      recurrenceNote({ group_prior_deliveries: 34, group_first_delivered_at: first }),
    ).toBe(`Recurring: 34 earlier deliveries since ${formatDate(first)}`)
  })

  it('counts one earlier delivery in the singular', () => {
    expect(recurrenceNote({ group_prior_deliveries: 1, group_first_delivered_at: null })).toBe(
      'Recurring: 1 earlier delivery',
    )
  })

  it('says nothing for a first delivery or a row from before the history was kept', () => {
    expect(recurrenceNote({ group_prior_deliveries: 0, group_first_delivered_at: null })).toBeNull()
    expect(recurrenceNote({})).toBeNull()
  })
})

describe('rescoreNote', () => {
  const deliveredAt = '2026-11-27T09:00:00Z'

  it('names when the delivered verdict was reached once a re-score cleared it', () => {
    const detected = '2026-11-26T15:05:00Z'
    expect(rescoreNote({ still_flagged: false, detected_at: detected }, deliveredAt)).toBe(
      `Delivered as an anomaly at ${formatDateTime(detected)}; a later re-score no longer flags this bucket.`,
    )
  })

  it('falls back to the delivery time on a row without a detection time', () => {
    expect(rescoreNote({ still_flagged: false, detected_at: null }, deliveredAt)).toContain(
      `at ${formatDateTime(deliveredAt)};`,
    )
  })

  it('stays quiet while the series still agrees, or when the API cannot tell', () => {
    expect(rescoreNote({ still_flagged: true, detected_at: null }, deliveredAt)).toBeNull()
    expect(rescoreNote({ still_flagged: null, detected_at: null }, deliveredAt)).toBeNull()
    expect(rescoreNote({}, deliveredAt)).toBeNull()
  })
})
