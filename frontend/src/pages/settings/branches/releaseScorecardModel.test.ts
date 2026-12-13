import { describe, expect, it } from 'vitest'
import type { ReleaseScorecard, ReleaseScorecardEvent } from '@/types'
import {
  cellVerdict,
  codeLocationText,
  eventLabel,
  scopeKnown,
  sortEvents,
  totalsSummary,
} from './releaseScorecardModel'

function event(over: Partial<ReleaseScorecardEvent>): ReleaseScorecardEvent {
  return {
    event_id: 'e1',
    branch_id: 'b1',
    event_type_name: 'checkout',
    name: 'started',
    deleted: false,
    verdict: 'arrived',
    cells: [],
    ...over,
  }
}

const totals = (over: Partial<ReleaseScorecard['totals']>): ReleaseScorecard['totals'] => ({
  events: 0,
  arrived: 0,
  arrived_late: 0,
  too_early: 0,
  missing: 0,
  not_in_scan: 0,
  unknown: 0,
  breaks_contract: 0,
  ...over,
})

describe('releaseScorecardModel', () => {
  it('lists missing events first, then by name', () => {
    const sorted = sortEvents([
      event({ event_id: '1', name: 'b', verdict: 'arrived' }),
      event({ event_id: '2', name: 'z', verdict: 'missing' }),
      event({ event_id: '3', name: 'a', verdict: 'arrived' }),
    ])
    expect(sorted.map((e) => e.event_id)).toEqual(['2', '3', '1'])
  })

  it('summarises totals, skipping empty buckets', () => {
    expect(totalsSummary(totals({ events: 3, arrived: 2, missing: 1 }))).toBe(
      '3 events: 2 arrived, 1 missing',
    )
    expect(totalsSummary(totals({ events: 1 }))).toBe('1 event')
  })

  it('labels an event with its type and falls back for a missing name', () => {
    expect(eventLabel(event({}))).toBe('checkout:started')
    expect(eventLabel(event({ event_type_name: null, name: null }))).toBe('Unnamed event')
  })

  it('reads the first code location', () => {
    expect(codeLocationText(event({}))).toBeNull()
    expect(
      codeLocationText(event({ in_code: [{ path: 'a/b.ts', line: 4, status: 'ok' }] })),
    ).toBe('a/b.ts:4')
  })

  it('reads a scan with no cell as unknown', () => {
    const scan = { scan_config_id: 's1' } as ReleaseScorecard['scans'][number]
    expect(cellVerdict(event({}), scan)).toBe('unknown')
    expect(
      cellVerdict(
        event({ cells: [{ scan_config_id: 's1', verdict: 'missing', target_count: 0 }] }),
        scan,
      ),
    ).toBe('missing')
  })

  it('knows the scope only when every branch has a saved list', () => {
    const base = { branches: [] } as unknown as ReleaseScorecard
    expect(scopeKnown(base)).toBe(true)
    const unknown = {
      branches: [{ scope_known: true }, { scope_known: false }],
    } as unknown as ReleaseScorecard
    expect(scopeKnown(unknown)).toBe(false)
  })
})
