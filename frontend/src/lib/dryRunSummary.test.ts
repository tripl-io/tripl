import { describe, expect, it } from 'vitest'

import type { AnomalySettingsDryRunSummary } from '@/types'

import {
  appearingVerdictText,
  disappearingVerdictText,
  DRY_RUN_CAVEAT,
  dryRunHeadline,
  historyShortText,
  isFinalStatus,
  losesRealIssue,
  partialText,
  progressText,
  queueText,
} from './dryRunSummary'

const ZERO = { appeared: 0, disappeared: 0, draft: 0, saved: 0 }
const TALLY = { expected: 0, false_positive: 0, none: 0, real_issue: 0, tracking_bug: 0 }

function summary(overrides: Partial<AnomalySettingsDryRunSummary> = {}): AnomalySettingsDryRunSummary {
  return {
    appeared: 3,
    by_scope_type: {},
    disappeared: 121,
    ignore_overrides: false,
    planned: ZERO,
    scopes_scored: 498,
    scopes_total: 498,
    scopes_unscored: 0,
    signals_draft: 64,
    signals_saved: 182,
    signals_truncated: 0,
    stored_signals_reference: 170,
    verdicts: { appeared: TALLY, disappeared: TALLY },
    weeks: 2,
    window_end: '2026-07-15T00:00:00Z',
    window_start: '2026-07-01T00:00:00Z',
    ...overrides,
  }
}

const SAVED_KNOBS = {
  sigma_threshold: 3,
  min_expected_count: 10,
  baseline_window_buckets: 14,
  min_history_buckets: 336,
  detect_project_total: true,
  detect_event_types: true,
  detect_events: true,
  detect_metrics: true,
}

describe('dry run summary text', () => {
  it('writes the headline the design promises', () => {
    expect(dryRunHeadline(summary())).toBe('Last 2 weeks: 182 signals → 64 (121 disappear, 3 appear)')
  })

  it('says "week" for a single week', () => {
    expect(dryRunHeadline(summary({ weeks: 1 }))).toMatch(/^Last week:/)
  })

  it('keeps the caveat honest about alerts', () => {
    expect(DRY_RUN_CAVEAT).toBe('As of now, for this period; not a count of alerts that were sent.')
  })

  it('reports queue position and progress', () => {
    expect(queueText({ status: 'pending', queue_position: 2 })).toBe('Waiting: 2 runs ahead')
    expect(queueText({ status: 'pending', queue_position: 1 })).toBe('Waiting: 1 run ahead')
    expect(queueText({ status: 'running', queue_position: 0 })).toBeNull()
    expect(progressText({ scopes_done: 140, scopes_total: 498 })).toBe('Scoring 140 of 498 series')
  })

  it('names how many series a partial run scored', () => {
    expect(partialText(summary())).toBeNull()
    const partial = summary({ scopes_scored: 312, scopes_unscored: 186, partial_reason: 'time_budget' })
    expect(partialText(partial)).toBe(
      'Scored 312 of 498 series (the busiest) within the time budget; counts cover only these.',
    )
    expect(partialText(summary({ scopes_scored: 10, scopes_unscored: 488, partial_reason: 'cancelled' })))
      .toContain('Cancelled after scoring 10 of 498 series')
  })

  it('tallies the verdicts of disappearing signals', () => {
    expect(disappearingVerdictText({ ...TALLY, false_positive: 40, real_issue: 2, none: 79 })).toBe(
      'Disappearing: 40 marked false positive, 2 marked real issue, 79 without a verdict.',
    )
    expect(appearingVerdictText(TALLY)).toBe('Appearing: never stored, so rarely judged.')
    expect(losesRealIssue(summary())).toBe(false)
    expect(losesRealIssue(summary({ verdicts: { appeared: TALLY, disappeared: { ...TALLY, real_issue: 1 } } })))
      .toBe(true)
  })

  it('lists the scans without enough history', () => {
    expect(historyShortText(summary())).toBeNull()
    const short = summary({
      history_short: [
        { scan_config_id: 'a', scan_config_name: 'Events', needed_from: '2026-06-01T00:00:00Z' },
      ],
    })
    expect(historyShortText(short)).toContain('1 scan (Events)')
    const knobs = { ...SAVED_KNOBS }
    expect(historyShortText(short, { saved: knobs, draft: knobs })).toContain('same buckets')
    const shorter = historyShortText(short, { saved: knobs, draft: { ...knobs, min_history_buckets: 48 } })
    expect(shorter).toContain('different amount of history')
    expect(shorter).not.toContain('same buckets')
  })

  it('knows which statuses are final', () => {
    expect(isFinalStatus('pending')).toBe(false)
    expect(isFinalStatus('running')).toBe(false)
    for (const status of ['completed', 'partial', 'cancelled', 'failed'] as const) {
      expect(isFinalStatus(status)).toBe(true)
    }
  })
})
