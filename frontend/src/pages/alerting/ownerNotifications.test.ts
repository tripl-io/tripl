import { describe, expect, it } from 'vitest'

import {
  notifyOwnersResultSummary,
  ownerSourceOf,
  ownersLabel,
} from './ownerNotifications'

describe('ownersLabel', () => {
  it('names each owner with an @, as the event type owners they are', () => {
    expect(ownersLabel([
      { user_id: 'u-1', name: 'anna' },
      { user_id: 'u-2', name: 'oleg' },
    ], 'event_type')).toBe('Event type owners: @anna, @oleg')
    expect(ownersLabel([{ user_id: 'u-1', name: 'anna' }], 'event_type')).toBe('Event type owner: @anna')
  })

  it("names a catalog metric's owner plainly", () => {
    expect(ownersLabel([{ user_id: 'u-1', name: 'anna' }], 'metric')).toBe('Owner: @anna')
  })

  it('is null when there is nobody to name', () => {
    expect(ownersLabel([], 'event_type')).toBeNull()
    expect(ownersLabel(undefined, 'metric')).toBeNull()
    expect(ownersLabel(null, 'event_type')).toBeNull()
  })
})

describe('ownerSourceOf', () => {
  it("reads a metric's owner, and an event type's owners for everything about an event", () => {
    expect(ownerSourceOf('metric')).toBe('metric')
    for (const scope of ['event', 'event_type', 'schema', 'release_regression', 'lifecycle'] as const) {
      expect(ownerSourceOf(scope)).toBe('event_type')
    }
  })
})

describe('notifyOwnersResultSummary', () => {
  it('says so when nobody could be notified', () => {
    expect(notifyOwnersResultSummary([])).toBe('No owners to notify.')
  })

  it('separates who was told from who was not, and why', () => {
    expect(notifyOwnersResultSummary([
      { user_id: 'u-1', name: 'Anna', told: true },
      { user_id: 'u-2', name: 'Oleg', told: false, reason: 'asked less than 10 minutes ago' },
      { user_id: 'u-3', name: 'Ivan', told: false, reason: 'muted notifications about this' },
    ])).toBe(
      'Told Anna. Not told: Oleg (asked less than 10 minutes ago), Ivan (muted notifications about this).',
    )
  })

  it('handles owners who were all told', () => {
    expect(notifyOwnersResultSummary([
      { user_id: 'u-1', name: 'Anna', told: true },
      { user_id: 'u-2', name: 'Oleg', told: true },
    ])).toBe('Told Anna, Oleg.')
  })

  it('handles owners who were all skipped', () => {
    expect(notifyOwnersResultSummary([
      { user_id: 'u-1', name: 'Anna', told: false, reason: 'you are the one asking' },
    ])).toBe('Not told: Anna (you are the one asking).')
  })
})
