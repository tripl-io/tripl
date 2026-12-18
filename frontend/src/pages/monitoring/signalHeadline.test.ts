import { describe, expect, it } from 'vitest'
import { formatSignalHeadline } from './signalHeadline'

describe('formatSignalHeadline', () => {
  it('leads with the hour, the counts, the delta and the period compared', () => {
    const line = formatSignalHeadline(
      { bucket: '2026-01-01T18:00:00', actual_count: 45, expected_count: 93 },
      'hour',
    )
    expect(line).toContain('45 vs 93')
    expect(line).toContain('−52%')
    expect(line.endsWith('one hour')).toBe(true)
  })

  it('says no baseline instead of a percentage when nothing was expected', () => {
    const line = formatSignalHeadline(
      { bucket: '2026-01-01T18:00:00', actual_count: 5, expected_count: 0 },
      'day',
    )
    expect(line).toContain('no baseline')
    expect(line).toContain('one day')
  })

  it('names the date next to the hour when the chart spans days', () => {
    const signal = { bucket: '2026-01-01T18:00:00', actual_count: 45, expected_count: 93 }
    const bare = formatSignalHeadline(signal, 'hour')
    const dated = formatSignalHeadline(signal, 'hour', true)
    expect(dated).not.toBe(bare)
    expect(dated).toMatch(/Jan 1/)
    expect(bare).not.toMatch(/Jan 1/)
  })
})
