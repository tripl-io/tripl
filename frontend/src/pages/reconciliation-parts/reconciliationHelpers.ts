import type { CoverageBucket, CoverageSummary } from '@/api/reconciliation'
import type { ShadowEventStatus } from '@/api/reconciliation'
import { DEAD_EVENT_DAYS, dataMatchHelp } from '@/lib/coverage'
import { countOf } from '@/lib/plural'
import { coverageTone, toneVar } from '@/lib/statusLexicon'

export const COVERAGE_DAYS = 14 as const
// Deliberately NOT COVERAGE_DAYS. Dead events answer a different question than
// the data-match card ("has this implemented event gone silent?" vs "what share
// of occurrences matched the plan?"), and Coverage's "Missing events"
// panel links straight into this one. While that panel used 30 days and this
// one 14, the hand-off silently widened the population — 14 days is a weaker
// silence test, so this list showed MORE events than the count the user clicked.
// Both now share one constant, which also matches the backend
// default and the Events page's "Silent > 30d" filter. The panel subtitle names
// the window, so the page never leaves the look-back implicit.
export const DEAD_DAYS = DEAD_EVENT_DAYS
export const SHADOW_TABS: readonly ShadowEventStatus[] = ['new', 'accepted', 'dismissed']
export const SHADOW_TAB_LABEL: Record<ShadowEventStatus, string> = {
  new: 'New',
  accepted: 'Accepted',
  dismissed: 'Dismissed',
}
// Both panels show 50 rows at a time and ask for the next page with the same
// "Show N more": the inbox by offset on the server, the missing list over the
// array it already holds. One size keeps the two lists the same height.
export const PAGE_SIZE = 50

export type BulkAction = 'accept' | 'dismiss'
export interface BulkProgress {
  action: BulkAction
  done: number
  total: number
}

// One-line clarifier for the headline number. It reads as "coverage" but is a
// different measure than the Coverage page's plan-coverage KPI, so spell out the
// distinction to stop the two governance views looking contradictory. Both
// pages' wording lives in lib/coverage, so neither can misdescribe the other.
export const DATA_MATCH_HELP = dataMatchHelp(COVERAGE_DAYS)

// Ceiling for an imperfect match. `coverage_pct` arrives rounded to 2 dp, so a
// single unmatched occurrence in 672 million comes back as exactly 100.0 and any
// rounding of it prints "100%" — a perfect score over an imperfect match.
// 100% is reserved for matched === total; everything else is
// held just below it.
const MAX_IMPERFECT_MATCH_PCT = 99.9

/**
 * Headline percentage for the Data match card. "100%" is reserved for a
 * genuinely complete match; anything that would otherwise round UP to it is
 * rounded DOWN instead, so the headline never claims a perfect score over an
 * imperfect match.
 */
export function formatMatchPct(summary: CoverageSummary): string {
  if (summary.total_count > 0 && summary.matched_count >= summary.total_count) {
    return '100%'
  }
  const rounded = Math.round(summary.coverage_pct)
  if (rounded < 100) return `${rounded}%`
  // Rounding up here would print a perfect score over an unmatched occurrence,
  // so round down to a tenth and hold the result below 100. A 672-million-row
  // window with one miss arrives as exactly 100.0 (the backend already rounded
  // to 2 dp) and lands on the 99.9 ceiling; a genuine 99.6 keeps its own value
  // instead of being inflated to it.
  const flooredToTenth = Math.floor(summary.coverage_pct * 10) / 10
  return `${Math.min(flooredToTenth, MAX_IMPERFECT_MATCH_PCT)}%`
}

// Coverage heatmap colour. Resolved through the shared status lexicon so good
// coverage reads green (success) — matching the overview KPI — instead of the
// brand/accent it painted before.
export function coverageColor(pct: number): string {
  return toneVar(coverageTone(pct))
}

export function bucketPct(bucket: CoverageBucket): number {
  if (bucket.total_count <= 0) return 0
  return Math.min(100, (bucket.matched_count / bucket.total_count) * 100)
}

/**
 * A day's match as a whole percent for labels. Like the headline, 100 is kept
 * for a day where every occurrence matched; an imperfect day never rounds up
 * to it.
 */
export function bucketLabelPct(bucket: CoverageBucket): number {
  if (bucket.total_count > 0 && bucket.matched_count >= bucket.total_count) return 100
  return Math.min(Math.round(bucketPct(bucket)), 99)
}

export function hasBucketData(bucket: CoverageBucket): boolean {
  return bucket.total_count > 0
}

// Coverage is "steady" when every bucket has data and rounds to the same
// whole percent — the histogram then carries no signal worth its visual
// weight. A bucket without data is never steady: the gap is the signal.
export function hasCoverageVariation(items: CoverageBucket[]): boolean {
  const [head] = items
  if (items.length < 2 || !head) return false
  const first = bucketLabelPct(head)
  return items.some((bucket) => !hasBucketData(bucket) || bucketLabelPct(bucket) !== first)
}

export type BucketUnit = 'hour' | 'day'

const HOUR_MS = 60 * 60 * 1000

/**
 * What one bucket spans, read off the spacing of the buckets themselves. The
 * backend buckets per scan run (hourly for the demo), not per day, so counting
 * buckets as days printed "on each of the last 335 days" inside a 14-day panel.
 * Anything under a day reads as hourly; a single bucket or unparsable
 * timestamps fall back to days.
 */
export function bucketUnit(items: CoverageBucket[]): BucketUnit {
  let smallest = Number.POSITIVE_INFINITY
  for (let i = 1; i < items.length; i += 1) {
    const prev = items[i - 1]
    const next = items[i]
    if (!prev || !next) continue
    const gap = Date.parse(next.bucket) - Date.parse(prev.bucket)
    if (Number.isFinite(gap) && gap > 0) smallest = Math.min(smallest, gap)
  }
  return smallest < 24 * HOUR_MS ? 'hour' : 'day'
}

/** Spoken summary of the histogram: the window, the range, the latest bucket, and the gaps. */
export function describeDataMatch(items: CoverageBucket[], days: number, unit: BucketUnit): string {
  const withData = items.filter(hasBucketData)
  const parts = [`Data match per ${unit} over the last ${countOf(days, 'day', 'days')}`]
  const latest = withData[withData.length - 1]
  if (latest) {
    const pcts = withData.map(bucketLabelPct)
    parts.push(
      `lowest ${Math.min(...pcts)}%`,
      `highest ${Math.max(...pcts)}%`,
      `latest ${bucketLabelPct(latest)}% on ${latest.bucket}`,
    )
  }
  const noData = items.length - withData.length
  if (noData > 0) parts.push(`${countOf(noData, unit, `${unit}s`)} without data`)
  return parts.join('; ')
}

// Faint reference lines on the fixed 0–100% scale, so a bar's height reads as
// a value rather than only relative to its neighbours.
export const GRIDLINES_PCT = [100, 50] as const
