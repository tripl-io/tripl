import { describe, expect, it } from 'vitest'
import { buildStartHere } from './startHere'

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
