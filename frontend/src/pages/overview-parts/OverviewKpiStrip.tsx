import type { ComponentProps, ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import { Sparkline } from '@/components/primitives/sparkline'
import { StatValueSkeleton } from '@/components/states'
import { formatPlanCoverage, planCoverageTone } from '@/lib/coverage'
import { formatNumber } from '@/lib/format'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import type { Project } from '@/types'
import { newEventsTrendLabel } from './overviewHelpers'

/**
 * A KPI that opens where its number is worked on. The whole stat is
 * the link, so its name reads "In review 8".
 */
function KpiLink({ to, children }: { to?: string; children: ReactNode }) {
  if (!to) return <>{children}</>
  return (
    <Link
      to={to}
      className="-m-1 block rounded-sm p-1 no-underline outline-none transition-colors hover:bg-[var(--surface-hover)] focus-visible:ring-2 focus-visible:ring-[var(--accent)] text-inherit"
    >
      {children}
    </Link>
  )
}

/** Says what a headline number counts, next to its caption, in the caption's own quiet voice. */
function ScopeNote({ children }: { children: ReactNode }) {
  return <span className="font-normal normal-case tracking-normal text-fg-faint">· {children}</span>
}

export function OverviewKpiStrip({
  slug,
  summary,
  reviewCount,
  hasSignalsData,
  signalsIsError,
  signalCount,
  newEventsSeries,
  chartStyle,
}: {
  slug: string | undefined
  summary: Project['summary'] | undefined
  reviewCount: number
  hasSignalsData: boolean
  signalsIsError: boolean
  signalCount: number
  newEventsSeries: number[]
  chartStyle: ComponentProps<typeof Sparkline>['variant']
}) {
  return (
    <MiniStatStrip boxed balanced>
      {/* Neutral figures by default; only the exceptions carry a colour.
          A pending value is a skeleton, never a "0". */}
      <MiniStat
        label="Active events"
        labelAddon={<ScopeNote>in the plan</ScopeNote>}
        value={summary ? formatNumber(summary.active_event_count) : <StatValueSkeleton />}
      />
      <MiniStat
        label="Implemented"
        labelAddon={<ScopeNote>found in code</ScopeNote>}
        value={summary ? formatNumber(summary.implemented_event_count) : <StatValueSkeleton />}
      />
      {/* "In review", the one name for the status count everywhere:
          the tile, the Events tab and the glossary. */}
      <KpiLink to={slug ? projectPath(currentOrgSlug(), slug, '/events/review') : undefined}>
        <MiniStat
          label="In review"
          labelAddon={<ScopeNote>found by scans</ScopeNote>}
          value={summary ? formatNumber(reviewCount) : <StatValueSkeleton />}
        />
      </KpiLink>
      <KpiLink to={slug ? projectPath(currentOrgSlug(), slug, '/anomalies') : undefined}>
        <MiniStat
          label="Significant signals"
          labelAddon={<ScopeNote>any scope</ScopeNote>}
          value={
            hasSignalsData ? (
              formatNumber(signalCount)
            ) : signalsIsError ? (
              '—'
            ) : (
              <StatValueSkeleton />
            )
          }
          tone={hasSignalsData && signalCount > 0 ? 'danger' : 'neutral'}
          valueTone={hasSignalsData && signalCount > 0 ? 'danger' : undefined}
          // The one pulse on the page: the rows below are static. MiniStat
          // draws its pulse in the delta, so the delta is the dot alone:
          // a visible word read "Open signals 3 active", the same idea
          // twice. Screen readers still hear it, in the signal's own word
          // "open" ("active" is what the events tile counts).
          pulse={signalCount > 0}
          delta={signalCount > 0 ? <span className="sr-only">open</span> : undefined}
        />
      </KpiLink>
      {/* "Plan coverage", as on the Coverage page it opens, in the same
          colour there and here. */}
      <KpiLink to={slug ? projectPath(currentOrgSlug(), slug, '/coverage') : undefined}>
        <MiniStat
          label="Plan coverage"
          labelAddon={<ScopeNote>of active</ScopeNote>}
          // Nothing planned yet reads "—": no score, rather than a 0%.
          value={
            summary ? (
              formatPlanCoverage(summary.implemented_event_count, summary.active_event_count)
            ) : (
              <StatValueSkeleton />
            )
          }
          // The counts behind the percentage, printed with it. The delta
          // slot takes the tone off the figure, so the figure keeps it.
          valueTone={
            summary
              ? planCoverageTone(summary.implemented_event_count, summary.active_event_count)
              : undefined
          }
          delta={
            summary && summary.active_event_count > 0
              ? `${formatNumber(summary.implemented_event_count)} of ${formatNumber(summary.active_event_count)} active events implemented`
              : undefined
          }
        />
      </KpiLink>
      {newEventsSeries.length > 1 && (
        <>
          {/* Stacked like the MiniStat columns (caption above, figure below):
              same `gap-px` label→figure rhythm and a 24px figure so the top
              caption sits on the same baseline as the numeric stats in this
              `items-center` row. `shrink-0` keeps its room when the strip
              wraps, and `pr-1` lifts the line off the card edge (the SVG draws
              to x=width with overflow visible) so it reads as a finished stat
              rather than a stray line crammed against the edge. Tooltip +
              role="img" alt spell out what the line is (issue #12). */}
          <div
            className="m-0 flex shrink-0 flex-col gap-px pr-1"
            title="New events added per day over the last 14 days"
          >
            <span
              className="micro-label text-fg-tertiary"
            >
              New events · 14d
            </span>
            <div role="img" aria-label={newEventsTrendLabel(newEventsSeries)}>
              <Sparkline
                data={newEventsSeries}
                variant={chartStyle}
                width={120}
                height={24}
              />
              <span className="sr-only">
                New events added by day: {newEventsSeries.map((c) => formatNumber(c)).join(', ')}.
              </span>
            </div>
          </div>
        </>
      )}
    </MiniStatStrip>
  )
}
