import { describe, expect, it } from 'vitest'
import { buildStartHere, pickTopIncident } from './startHere'

const none = {
  attentionSources: [],
  failingScans: 0,
  failingDestinations: 0,
  openIncidents: 0,
  significantSignals: 0,
  reviewCount: 0,
}

describe('buildStartHere', () => {
  it('is empty for a healthy project', () => {
    expect(buildStartHere(none)).toEqual([])
  })

  it('puts a failing source first, then incidents, and caps at three', () => {
    const actions = buildStartHere({
      ...none,
      attentionSources: [{ id: 's1', name: 'Warehouse' }],
      openIncidents: 142,
      significantSignals: 45,
      reviewCount: 1329,
    })
    expect(actions.map((a) => a.id)).toEqual(['source', 'incidents', 'signals'])
    expect(actions[0]?.target).toEqual({ kind: 'source', sourceId: 's1' })
    expect(actions[1]?.label).toBe('Triage 142 open incidents')
    expect(actions[2]?.label).toBe('Look at 45 significant deviations')
  })

  it('falls through to the review queue when nothing else needs you', () => {
    const actions = buildStartHere({ ...none, reviewCount: 3 })
    expect(actions).toHaveLength(1)
    expect(actions[0]?.target).toEqual({ kind: 'review' })
  })

  it('sends several attention sources to the data sources list', () => {
    const [a] = buildStartHere({
      ...none,
      attentionSources: [
        { id: 'a', name: 'A' },
        { id: 'b', name: 'B' },
      ],
    })
    expect(a?.label).toBe('Check 2 data sources')
    expect(a?.target).toEqual({ kind: 'sources' })
  })

  it('gives failing scans and broken destinations their own ids', () => {
    expect(buildStartHere({ ...none, failingScans: 2 }).map((a) => a.id)).toEqual(['scans'])
    expect(buildStartHere({ ...none, failingDestinations: 1 }).map((a) => a.id)).toEqual([
      'destinations',
    ])
    // One delivery action at a time: scans win over destinations.
    expect(
      buildStartHere({ ...none, failingScans: 1, failingDestinations: 1 }).map((a) => a.id),
    ).toEqual(['scans'])
  })
})

const NOW = Date.parse('2026-12-18T12:00:00Z')
const inc = (id: string, expected: number, actual: number, hoursAgo: number, direction: 'drop' | 'spike' = 'drop') => ({
  correlation_group_id: id,
  direction,
  actual_count: actual,
  expected_count: expected,
  latest_delivery_at: new Date(NOW - hoursAgo * 3_600_000).toISOString(),
  scope_names: [id],
  scope_ref: id,
})

describe('pickTopIncident', () => {
  it('is null without incidents', () => {
    expect(pickTopIncident(undefined, NOW)).toBeNull()
    expect(pickTopIncident([], NOW)).toBeNull()
  })

  it('takes the largest absolute change among recent incidents, newest on a tie', () => {
    expect(pickTopIncident([inc('a', 100, 0, 1), inc('b', 5000, 4000, 2), inc('c', 2000, 0, 30)], NOW)?.correlation_group_id).toBe('c')
    expect(pickTopIncident([inc('a', 100, 0, 5), inc('b', 100, 0, 1)], NOW)?.correlation_group_id).toBe('b')
  })

  it('ignores incidents older than a week unless nothing else is left', () => {
    expect(pickTopIncident([inc('old', 99999, 0, 24 * 10), inc('new', 10, 0, 1)], NOW)?.correlation_group_id).toBe('new')
    expect(pickTopIncident([inc('old', 99999, 0, 24 * 10)], NOW)?.correlation_group_id).toBe('old')
  })
})

describe('buildStartHere with a chosen incident', () => {
  it('names the incident, says why and keeps the queue link', () => {
    const [a] = buildStartHere({ ...none, openIncidents: 158, topIncident: inc('page_view', 12000, 0, 1) })
    expect(a?.label).toBe('Look into page_view: dropped to zero')
    expect(a?.why).toContain('158 open incidents')
    expect(a?.why).toContain('expected 12,000, saw 0')
    expect(a?.target).toEqual({ kind: 'incident', incidentId: 'page_view' })
    expect(a?.secondary).toEqual({ label: 'All 158 open incidents', target: { kind: 'alerting' } })
  })
})
