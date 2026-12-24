import type { NewcomerRole } from '@/components/newcomer-card'
import { APP_LOCALE, formatNumber } from '@/lib/format'
import { formatRatioDelta } from '@/lib/percentDelta'
import { canManageProject, canWriteProject } from '@/lib/permissions'
import {
  dataSourceHealthLexeme,
  isDataSourceStale,
  type StatusLexeme,
} from '@/lib/statusLexicon'
import type { AuthUser, DataSource, EventMetricPoint, Project } from '@/types'

export const ACTIVITY_LIMIT = 8
// The magnitude gate lives in @/lib/signalMagnitude, shared with AnomaliesPage,
// the top-bar bell and the backend's metrics_insights_service. Gating the "Open
// signals" headline on it keeps the number equal to the sidebar badge (project
// summary monitoring_signal_count) and the Anomalies page's default
// "Significant" view.
// The volume card asked for the scan's ENTIRE metric history — the endpoint's
// from/to simply were never passed — so it was still fetching 2.2 s after every
// other panel on the page had rendered. Seven days matches the
// documented default window for project-total charts.
export const VOLUME_WINDOW_DAYS = 7
export const VOLUME_WINDOW_MS = VOLUME_WINDOW_DAYS * 24 * 60 * 60 * 1000
// Says what the card covers, set against Top events' "Across every scan in
// this project." below it, rather than what it is not.
export const VOLUME_SUBTITLE = 'This scan only — Top events below counts every scan.'

export interface VolumeSummary {
  /** Events in the buckets that started in the last 24 hours. */
  last24h: number
  /** % change against the 24 hours before; null when those are not covered. */
  changePct: number | null
  /** The newest flagged bucket, for the sparkline's anomaly marker. */
  lastAnomalyIdx: number | null
  /** "Sep 19": where the line starts. */
  firstLabel: string
}

const DAY_MS = 24 * 60 * 60 * 1000

/**
 * The volume card's headline. The card read "6,556 · latest bucket":
 * one partial hour, not a meaningful total. This sums the last 24 hours and
 * compares them with the 24 before — the newest bucket is still filling, so a
 * small dip in the change is expected late in an hour.
 */
export function summarizeVolume(points: EventMetricPoint[], now: number = Date.now()): VolumeSummary {
  let last24h = 0
  let prior24h = 0
  let priorCovered = false
  let lastAnomalyIdx: number | null = null
  for (let index = 0; index < points.length; index += 1) {
    const point = points[index]!
    if (point.is_anomaly) lastAnomalyIdx = index
    const start = Date.parse(point.bucket)
    if (Number.isNaN(start)) continue
    if (start > now - DAY_MS) last24h += point.count
    else if (start > now - 2 * DAY_MS) {
      prior24h += point.count
      priorCovered = true
    }
  }
  const first = points[0] ? new Date(points[0].bucket) : null
  return {
    last24h,
    changePct: priorCovered && prior24h > 0 ? ((last24h - prior24h) / prior24h) * 100 : null,
    lastAnomalyIdx,
    firstLabel:
      first && !Number.isNaN(first.getTime())
        ? first.toLocaleDateString(APP_LOCALE, { month: 'short', day: 'numeric' })
        : '',
  }
}

export function volumeHeadlineLabel(summary: VolumeSummary): string {
  const change =
    summary.changePct == null
      ? ''
      : `, ${formatRatioDelta(summary.changePct)} against the 24 hours before`
  return `Volume in the last 24 hours: ${formatNumber(summary.last24h)}${change}`
}

// Text alternative for the volume sparkline: the SVG itself is
// aria-hidden, so the surrounding role="img" needs an accessible summary. Names
// the scan the series is scoped to rather than calling it the project
// total, which it never was.
export function volumeChartLabel(counts: number[], scanName: string | null): string {
  const scope = scanName ? `Volume sparkline for scan ${scanName}` : 'Volume sparkline'
  if (counts.length === 0) return scope
  const latest = counts[counts.length - 1]!
  const min = Math.min(...counts)
  const max = Math.max(...counts)
  return `${scope}. ${counts.length} buckets. Latest ${formatNumber(latest)}, range ${formatNumber(min)} to ${formatNumber(max)}.`
}

// Text alternative for the new-events trend sparkline (issue #12). Mirrors
// volumeChartLabel: the SVG is decorative, so the wrapping role="img" needs an
// accessible summary of what the 14-day line actually shows. It says "new
// events" because that is what the series counts — announcing it as "active
// events" made the screen-reader text state a falsehood.
export function newEventsTrendLabel(counts: number[]): string {
  if (counts.length === 0) return 'New events added per day over the last 14 days'
  const latest = counts[counts.length - 1]!
  const min = Math.min(...counts)
  const max = Math.max(...counts)
  return `New events added per day over the last 14 days. Latest ${formatNumber(latest)}, range ${formatNumber(min)} to ${formatNumber(max)}.`
}

// A green "healthy" badge over a months-old check is misleading. When the source
// was not seen working (test or scan) within the shared window we downgrade the label to "stale" and the recency is
// always made explicit ("checked 2mo ago" + an absolute timestamp tooltip) (M1).
export function sourceHealth(source: DataSource, now: number = Date.now()): StatusLexeme {
  return dataSourceHealthLexeme(source.last_test_status, isDataSourceStale(source, now))
}

/**
 * The newcomer card's role for this reader, or null when the checklist is
 * theirs: someone who manages the project (see {@link canManageProject}), a
 * demo (it has its own welcome), or a project not loaded yet.
 */
export function newcomerRoleFor(
  user: AuthUser | null | undefined,
  project: Project | undefined,
): NewcomerRole | null {
  if (!user || !project || project.is_demo) return null
  if (canManageProject(user, project)) return null
  return canWriteProject(user, project) ? 'editor' : 'viewer'
}
