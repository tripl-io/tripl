import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, ShieldCheck, ShieldX } from 'lucide-react'
import { projectsApi } from '@/api/projects'
import { reconciliationApi } from '@/api/reconciliation'
import { Button } from '@/components/ui/button'
import { InfoTip } from '@/components/info-tip'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { Panel } from '@/components/settings/kit'
import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { TermHint } from '@/components/term-hint'
import { TERM_HINTS } from '@/lib/termHints'
import { SectionSkeleton, StatValueSkeleton } from '@/components/states'
import { Chip } from '@/components/primitives/chip'
import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import {
  DEAD_EVENT_DAYS,
  PLAN_COVERAGE_HELP,
  formatNotImplementedBreakdown,
  formatPlanCoverage,
  planCoverageTone,
} from '@/lib/coverage'
import { formatRelativeTime } from '@/lib/datetime'
import { formatNumber } from '@/lib/format'
import { eventNameLabel } from '@/lib/eventName'
import { getMonitoringPath } from '@/lib/monitoring'
import { EventName } from '@/components/event-name'
import type { DeadEvent } from '@/api/reconciliation'
import { deadEventsKey, projectKey } from '@/lib/queryKeys'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'

// Window for "is this event still emitting data". Shared with Reconciliation's
// Dead events panel — the "Triage in Reconciliation" link below hands off to
// it, and two different windows made the destination list disagree with the
// count that sent the user there.
const DEAD_DAYS = DEAD_EVENT_DAYS
const GAP_PAGE = 50

// An event named from an unfilled template (`${action}`, `{{name}}`) or with
// an empty part (`tech:change:∅`) is an instrumentation bug to fix at the
// source, not a gap to triage: it would head the list as noise.
const PLACEHOLDER_NAME = /\$\{|\{\{|∅/

function isPlaceholderName(name: string): boolean {
  return PLACEHOLDER_NAME.test(name)
}

// The gap list is computed over a deliberately NARROWER population than the
// "Active events" stat above it: only implemented/live events that are old
// enough to have had a chance to emit can be "missing data".
// Said for the user, in an info tip beside the panel subtitle: the
// full-width line it used to be explained a cross-page discrepancy nobody had
// asked about and took four lines on a phone.
const GAP_BASIS_HELP = `Implemented events older than ${DEAD_DAYS} days that sent no data in the last ${DEAD_DAYS} days.`

// Every status that counts as active but not implemented: the coverage bar's
// remainder. Linked as an Events filter so "which ones?" has an answer.
const NOT_IMPLEMENTED_STATUSES = ['draft', 'in_review', 'ready_for_dev', 'deprecated'] as const

function notImplementedEventsPath(slug: string): string {
  const params = new URLSearchParams()
  for (const status of NOT_IMPLEMENTED_STATUSES) params.append('status', status)
  return projectPath(currentOrgSlug(), slug, `/events?${params}`)
}

export default function CoveragePage() {
  const { slug } = useParams<{ slug: string }>()

  const projectQuery = useQuery({
    queryKey: projectKey(slug),
    queryFn: () => projectsApi.get(slug!),
    enabled: !!slug,
  })
  const deadQuery = useQuery({
    queryKey: deadEventsKey(slug, DEAD_DAYS),
    queryFn: () => reconciliationApi.deadEvents(slug!, DEAD_DAYS),
    enabled: !!slug,
    staleTime: 60_000,
  })

  const [gapLimit, setGapLimit] = useState(GAP_PAGE)
  const summary = projectQuery.data?.summary
  const allDeadItems = deadQuery.data?.items ?? []
  const deadItems = allDeadItems.filter(item => !isPlaceholderName(item.name))
  const hiddenPlaceholders = allDeadItems.length - deadItems.length
  const deadTotal = (deadQuery.data?.total ?? allDeadItems.length) - hiddenPlaceholders
  // The type that most rows share ("Old") says nothing; a chip appears only on
  // the rows that differ from it.
  const commonType = (() => {
    const counts = new Map<string, number>()
    for (const item of deadItems) {
      const t = item.event_type_name ?? ''
      counts.set(t, (counts.get(t) ?? 0) + 1)
    }
    let best = ''
    let bestCount = 0
    for (const [t, n] of counts) {
      if (n > bestCount) {
        best = t
        bestCount = n
      }
    }
    return best
  })()

  // Plan (spec) coverage uses the canonical definition shared across the app:
  // the share of active (non-archived) events that are implemented.
  const active = summary?.active_event_count ?? 0
  const implemented = summary?.implemented_event_count ?? 0
  // Arithmetic remainder of the coverage bar. It is NOT the "In review" tile:
  // events that are neither implemented nor awaiting review (draft, ready for
  // dev …) land here too, so the bar is labelled "not implemented" rather than
  // "pending" to stop the two adjacent numbers reading as the same bucket.
  const notImplemented = Math.max(0, active - implemented)

  const isNewProject = !!summary && summary.event_count === 0
  const noGaps = !!deadQuery.data && !deadQuery.isError && deadTotal <= 0

  return (
    <PageContainer>
      <PageHeader
        eyebrow="Quality"
        title="Coverage"
        titleAddon={slug && <TermHint slug={slug} {...TERM_HINTS.coverage} />}
        description="How much of your active plan is implemented, and which implemented events have gone quiet."
        actions={
          slug ? (
            <Button asChild variant="outline" size="sm">
              <Link to={projectPath(currentOrgSlug(), slug, '/reconciliation')} className="no-underline">
                <ArrowRight aria-hidden="true" />
                Reconciliation
              </Link>
            </Button>
          ) : undefined
        }
      />

      {/* Rollup. Not on a new project: five zeros and a "0%" over the empty
          state below read as a failing grade, and Events and Scans show no
          strip on a first run either. */}
      {projectQuery.isError ? (
        <ErrorState
          title="Coverage unavailable"
          error={projectQuery.error}
          onRetry={() => {
            void projectQuery.refetch()
          }}
          compact
        />
      ) : isNewProject ? null : (
        <>
          <MiniStatStrip boxed>
            <MiniStat
              label="Plan coverage"
              value={summary ? formatPlanCoverage(implemented, active) : <StatValueSkeleton />}
              // The Overview's rule, so the tile it links from shows this figure
              // in the same colour.
              tone={summary ? planCoverageTone(implemented, active) : 'neutral'}
              labelAddon={<InfoTip help={PLAN_COVERAGE_HELP} label="About plan coverage" />}
            />
            <MiniStat
              label="Active events"
              value={summary ? formatNumber(active) : <StatValueSkeleton />}
            />
            <MiniStat
              label="Implemented"
              value={summary ? formatNumber(implemented) : <StatValueSkeleton />}
            />
            {/* "In review", the one name for the status count everywhere
                (#238); it was "Awaiting review" here only. Neutral, as on the
                Overview: a review queue is work in progress, not an exception. */}
            <MiniStat
              label="In review"
              value={summary ? formatNumber(summary.review_pending_event_count) : <StatValueSkeleton />}
            />
            {/* Archived events are outside the plan; a zero is a dead tile. */}
            {(summary?.archived_event_count ?? 0) > 0 && (
              <MiniStat label="Archived" value={formatNumber(summary?.archived_event_count ?? 0)} />
            )}
          </MiniStatStrip>

          {/* Coverage bar: implemented vs pending across the active plan */}
          {summary && active > 0 && (
            <CoverageBar
              slug={slug}
              implemented={implemented}
              notImplemented={notImplemented}
              inReview={summary.review_pending_event_count}
              coverageLabel={formatPlanCoverage(implemented, active)}
            />
          )}
        </>
      )}

      {/* New project: nothing planned yet */}
      {isNewProject ? (
        <div className="flex min-h-[40vh] items-center justify-center">
          <EmptyState
            icon={ShieldCheck}
            title="No events to cover yet"
            description="Once your tracking plan has events, this page shows how much of it is implemented and which implemented events have no data."
            action={
              slug ? (
                <Button asChild size="sm">
                  <Link to={projectPath(currentOrgSlug(), slug, '/events')} className="no-underline">
                    Go to Events
                    <ArrowRight aria-hidden="true" />
                  </Link>
                </Button>
              ) : undefined
            }
          />
        </div>
      ) : (
        /* Missing events: implemented events with no data in the window. Same name,
           subtitle and empty wording as Reconciliation's panel of the same list. */
        <Panel
          title="Missing events"
          subtitle={
            deadQuery.data ? (
              <span className="inline-flex items-center gap-1">
                {`${countOf(deadTotal, 'implemented event', 'implemented events')} with no data in the last ${DEAD_DAYS} days`}
                <InfoTip help={GAP_BASIS_HELP} label="About missing events" />
              </span>
            ) : undefined
          }
        >
          {deadQuery.isError ? (
            <div className="p-4">
              <ErrorState
                title="Missing events unavailable"
                error={deadQuery.error}
                onRetry={() => {
                  void deadQuery.refetch()
                }}
                compact
              />
            </div>
          ) : deadQuery.isLoading ? (
            <SectionSkeleton variant="rows" rows={3} label="Loading missing events…" />
          ) : noGaps ? (
            <EmptyState
              size="sm"
              headingLevel={3}
              icon={ShieldCheck}
              title={`No missing events in the last ${DEAD_DAYS} days`}
              description="Every implemented event has recent data."
            />
          ) : (
            <div className="divide-y border-border-subtle">
              {deadItems.slice(0, gapLimit).map((item) => (
                <GapRow key={item.event_id} item={item} slug={slug} commonType={commonType} />
              ))}
              {deadItems.length > gapLimit ? (
                <div className="flex items-center justify-between gap-2 px-4 py-2 text-caption text-fg-tertiary">
                  <span>
                    Showing {gapLimit} of {formatNumber(deadTotal)}
                  </span>
                  <Button variant="ghost" size="sm" onClick={() => setGapLimit(n => n + GAP_PAGE)}>
                    Show more
                  </Button>
                </div>
              ) : (
                deadTotal > deadItems.length &&
                slug && (
                  <div className="px-4 py-2 text-caption text-fg-tertiary">
                    Showing {formatNumber(deadItems.length)} of {formatNumber(deadTotal)} —{' '}
                    <Link
                      to={projectPath(currentOrgSlug(), slug, '/reconciliation')}
                      className="text-accent"
                    >
                      see Reconciliation for the full list
                    </Link>
                    .
                  </div>
                )
              )}
            </div>
          )}
          {hiddenPlaceholders > 0 && slug && (
            <div className="border-t px-4 py-2 text-caption text-fg-tertiary border-border-subtle">
              {countOf(hiddenPlaceholders, 'event', 'events')} with placeholder names hidden —{' '}
              <Link to={projectPath(currentOrgSlug(), slug, '/reconciliation')} className="text-accent">
                see Reconciliation
              </Link>
              .
            </div>
          )}
        </Panel>
      )}
    </PageContainer>
  )
}

function CoverageBar({
  slug,
  implemented,
  notImplemented,
  inReview,
  coverageLabel,
}: {
  slug: string | undefined
  implemented: number
  notImplemented: number
  /** The "In review" tile's count; part of the not-implemented remainder. */
  inReview: number
  /**
   * The headline's own formatting (`formatPlanCoverage`). `Math.round` here
   * announced 322 of 323 as "100% of active events are implemented".
   */
  coverageLabel: string
}) {
  const total = implemented + notImplemented
  const implementedPct = total > 0 ? (implemented / total) * 100 : 0
  const notImplementedCount = (
    <>
      <span
        className="font-semibold"
        style={{ color: notImplemented > 0 ? 'var(--warning)' : 'var(--fg)' }}
      >
        {formatNumber(notImplemented)}
      </span>{' '}
      not implemented
    </>
  )
  return (
    <div className="rounded-card border px-4 py-3 border-border-subtle">
      {/* The tiles above carry the implemented and active counts; the bar only
          names the remainder, which no tile shows. */}
      <div className="mb-2 text-caption text-fg-secondary">
        {slug && notImplemented > 0 ? (
          <Link
            to={notImplementedEventsPath(slug)}
            className="no-underline hover:underline text-inherit"
          >
            {notImplementedCount}
          </Link>
        ) : (
          <span>{notImplementedCount}</span>
        )}
      </div>
      <div
        className="flex h-2 overflow-hidden rounded-full bg-bg-sunken"
        role="img"
        aria-label={`${coverageLabel} of active events are implemented; ${formatNumber(notImplemented)} are not implemented yet.`}
      >
        <div style={{ width: `${implementedPct}%`, background: 'var(--success)' }} />
        <div style={{ width: `${100 - implementedPct}%`, background: 'var(--warning)' }} />
      </div>
      {notImplemented > 0 && (
        <p className="tnum mt-2 text-caption text-fg-tertiary">
          {formatNotImplementedBreakdown(inReview, notImplemented)}
        </p>
      )}
    </div>
  )
}

// Same drill-down and name rendering as Reconciliation's dead-event rows:
// the two lists show the same events one page apart.
function GapRow({
  item,
  slug,
  commonType,
}: {
  item: DeadEvent
  slug: string | undefined
  commonType: string
}) {
  const label = eventNameLabel(item.name)
  return (
    // Row height follows the Density setting.
    <div className="flex min-h-(--row-h) items-center gap-3 px-(--panel-pad) py-1">
      <ShieldX className="h-3.5 w-3.5 shrink-0 text-warning" aria-hidden="true" />
      {slug ? (
        <Link
          to={getMonitoringPath(slug, { scope_type: 'event', scope_ref: item.event_id })}
          className="min-w-0 flex-1 break-words line-clamp-2 text-body-sm font-medium hover:underline text-fg"
          title={label}
        >
          <EventName name={item.name} />
        </Link>
      ) : (
        <span
          className="min-w-0 flex-1 break-words line-clamp-2 text-body-sm font-medium text-fg"
          title={label}
        >
          <EventName name={item.name} />
        </span>
      )}
      {item.event_type_name && item.event_type_name !== commonType && (
        <Chip variant="outline" size="xs">
          {item.event_type_name}
        </Chip>
      )}
      {/* Narrow on a phone: "never" fits in 64px, and the room is the
          event name's. Same wording as Reconciliation's rows. */}
      <span className="tnum w-16 shrink-0 text-right text-micro text-fg-tertiary sm:w-28">
        {formatRelativeTime(item.last_seen_at)}
      </span>
    </div>
  )
}
