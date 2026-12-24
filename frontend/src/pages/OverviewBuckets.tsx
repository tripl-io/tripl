import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { reconciliationApi } from '@/api/reconciliation'
import { propertyDriftsApi, type PropertyDrift } from '@/api/propertyDrifts'
import { typeChangeSentence } from '@/lib/propertyDrift'
import { cn } from '@/lib/utils'
import { Dot } from '@/components/primitives/dot'
import { Panel } from '@/components/settings/kit'
import { Skeleton } from '@/components/ui/skeleton'
import { HiddenPlaceholdersNote } from '@/components/HiddenPlaceholdersNote'
import { DEAD_EVENT_DAYS, splitDeadEvents } from '@/lib/coverage'
import { formatRelativeTime } from '@/lib/datetime'
import { formatNumber } from '@/lib/format'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'
import {
  activePropertyDriftsKey,
  deadEventsKey,
  shadowEventsPreviewKey,
} from '@/lib/queryKeys'
import type { MonitoringSignal } from '@/types'
import { PanelLink } from './OverviewPanelLink'
import { MiddleTruncatedName } from './OverviewMiddleName'
import { SignalRow } from './OverviewSignalRow'

/** Rows a bucket shows before its "View all" link takes over. */
export const BUCKET_ROWS = 5
/** Of those, the rows held for broken properties when there are some. */
const DRIFT_ROWS = 2

const rowClass =
  'flex min-w-0 min-h-(--row-h) items-center gap-2 py-1 no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit'

/**
 * A property drift in the words an analyst uses: "event X lost property Y".
 * The sampler cannot tell which event carried a type change, so that one
 * names the property alone.
 */
function propertyDriftSentence(drift: PropertyDrift): string {
  const event = drift.event_name ?? 'An event'
  switch (drift.kind) {
    case 'missing_required':
      return `${event} lost property ${drift.variable_name}`
    case 'new_property':
      return `${event} sends a new property ${drift.variable_name}`
    case 'type_change':
      return typeChangeSentence(drift)
  }
}

/**
 * The top of Home: where the tracking plan and the warehouse disagree, in
 * three buckets. Each count is the total of the very list its "View all"
 * link opens, read through the same endpoint and filters (and, where that
 * page holds one, the same cache entry), so the two never disagree.
 */
export function OverviewBuckets({
  slug,
  branchId,
  signals,
  signalsPending,
  signalsError,
  scanned,
}: {
  slug: string
  branchId: string | null
  /** A scan has run, so the counts below compare something. */
  scanned: boolean
  /** The significant open signals: the Anomalies page's default view. */
  signals: MonitoringSignal[]
  signalsPending: boolean
  signalsError: boolean
}) {
  const org = currentOrgSlug()
  const shadowQuery = useQuery({
    queryKey: shadowEventsPreviewKey(slug, branchId, BUCKET_ROWS),
    queryFn: () =>
      reconciliationApi.shadowEvents(slug, { status: 'new', limit: BUCKET_ROWS }, branchId),
    staleTime: 60_000,
  })
  // The Reconciliation page's own key and window, so both read one entry.
  const deadQuery = useQuery({
    queryKey: deadEventsKey(slug, DEAD_EVENT_DAYS),
    queryFn: () => reconciliationApi.deadEvents(slug, DEAD_EVENT_DAYS),
    staleTime: 60_000,
  })
  // The Properties page's list of open drifts, under its key. Properties
  // lists drifts on the main branch only, so a branch leaves them out here.
  const onMain = branchId === null
  const driftsQuery = useQuery({
    queryKey: activePropertyDriftsKey(slug),
    queryFn: () => propertyDriftsApi.list(slug, { activeOnly: true }),
    staleTime: 60_000,
    enabled: onMain,
  })
  const driftsPending = onMain && driftsQuery.isPending

  const shadow = shadowQuery.data
  const dead = deadQuery.data ? splitDeadEvents(deadQuery.data) : undefined
  const drifts = onMain ? (driftsQuery.data?.items ?? []) : []
  const driftTotal = onMain ? driftsQuery.data?.total : undefined
  // A lost property is the break an analyst hears about first, so it leads.
  const sortedDrifts = [...drifts].sort(
    (a, b) => Number(b.kind === 'missing_required') - Number(a.kind === 'missing_required'),
  )
  const driftRows = sortedDrifts.slice(0, Math.min(DRIFT_ROWS, sortedDrifts.length))
  const signalRows = signals.slice(0, BUCKET_ROWS - driftRows.length)
  const extraDriftRows = sortedDrifts.slice(
    driftRows.length,
    driftRows.length + BUCKET_ROWS - driftRows.length - signalRows.length,
  )
  const reconciliationPath = projectPath(org, slug, '/reconciliation')
  const anomaliesPath = projectPath(org, slug, '/anomalies')
  const propertiesPath = projectPath(org, slug, '/variables')
  const loading = shadowQuery.isPending || deadQuery.isPending || driftsPending || signalsPending
  // Before any scan every list is empty because nothing was read, not because
  // the plan matches the warehouse; the panel must not say it does.
  const notCompared =
    !scanned &&
    !loading &&
    shadow?.total === 0 &&
    deadQuery.data?.total === 0 &&
    !signalsError &&
    signals.length === 0 &&
    drifts.length === 0

  return (
    <Panel
      title="What disagrees"
      subtitle={
        notCompared ? (
          <span>No scan has run yet, so nothing has been compared.</span>
        ) : (
          <BucketsSummary
            loading={loading}
            allClear={[
              shadow?.total,
              deadQuery.data?.total,
              signalsError ? undefined : signals.length,
              driftTotal,
            ].every((count) => count === 0)}
          />
        )
      }
    >
      {!notCompared && (
      <div className="divide-y border-border-subtle">
        <Bucket
          title="Undocumented"
          caption="Arrives in your warehouse but is not in the tracking plan."
          count={shadow?.total}
          href={reconciliationPath}
          pending={shadowQuery.isPending}
          error={shadowQuery.isError}
          empty="No undocumented events."
        >
          {shadow?.items.map((item) => (
            <Link key={item.id} to={reconciliationPath} className={rowClass}>
              <Dot tone="warning" size={7} />
              <MiddleTruncatedName
                name={item.event_name}
                className="flex-1 text-body-sm font-medium"
              />
              <span className="tnum hidden shrink-0 text-caption sm:inline text-fg-tertiary">
                {countOf(item.observed_count, 'row', 'rows')} · last seen{' '}
                {formatRelativeTime(item.last_seen_at)}
              </span>
            </Link>
          ))}
        </Bucket>
        <Bucket
          title="Missing"
          caption={`In the tracking plan but not arriving in the last ${DEAD_EVENT_DAYS} days${
            onMain ? '' : ', on the main branch'
          }.`}
          count={dead?.shown}
          note={
            <HiddenPlaceholdersNote
              count={dead?.hiddenPlaceholders ?? 0}
              reconciliationPath={reconciliationPath}
            />
          }
          href={reconciliationPath}
          pending={deadQuery.isPending}
          error={deadQuery.isError}
          empty="No missing events."
        >
          {dead?.items.slice(0, BUCKET_ROWS).map((item) => (
            <Link
              key={item.event_id}
              to={projectPath(org, slug, `/events/all/${item.event_id}`)}
              className={rowClass}
            >
              <Dot tone="neutral" size={7} />
              <MiddleTruncatedName name={item.name} className="flex-1 text-body-sm font-medium" />
              {/* Kept on a phone too: the name truncates instead, so the
                  "how long gone" half of the row is never the part dropped. */}
              <span className="shrink-0 text-caption text-fg-tertiary">
                {item.last_seen_at
                  ? `last seen ${formatRelativeTime(item.last_seen_at)}`
                  : 'never seen'}
              </span>
            </Link>
          ))}
        </Bucket>
        <Bucket
          title="Changed sharply"
          caption="Open anomalies and property changes."
          count={signalsPending || signalsError ? undefined : signals.length}
          href={anomaliesPath}
          pending={signalsPending}
          error={signalsError}
          empty={drifts.length > 0 ? undefined : 'Nothing changed sharply.'}
          extraLink={
            driftTotal ? (
              <PanelLink to={propertiesPath}>
                {countOf(driftTotal, 'property change', 'property changes')}
              </PanelLink>
            ) : undefined
          }
        >
          {driftRows.map((drift) => (
            <DriftRow key={drift.id} drift={drift} href={propertiesPath} />
          ))}
          {signalRows.map((signal) => (
            <SignalRow
              key={`${signal.scan_config_id ?? 'metric'}:${signal.scope_type}:${signal.scope_ref}:${signal.bucket}`}
              slug={slug}
              signal={signal}
            />
          ))}
          {extraDriftRows.map((drift) => (
            <DriftRow key={drift.id} drift={drift} href={propertiesPath} />
          ))}
        </Bucket>
      </div>
      )}
    </Panel>
  )
}

/**
 * The one line over the buckets: only the all-clear. With anything to show,
 * each bucket's heading carries its own count. A list that failed to load is
 * not counted as zero, so it never produces the all-clear.
 */
function BucketsSummary({ loading, allClear }: { loading: boolean; allClear: boolean }) {
  if (loading) return <span>Comparing the tracking plan with your warehouse…</span>
  if (allClear) return <span>Nothing undocumented, missing or changed sharply.</span>
  // Otherwise silent: each bucket's heading carries its own count, and the
  // same four numbers up here said every one of them twice.
  return null
}

function Bucket({
  title,
  caption,
  count,
  note,
  href,
  pending,
  error,
  empty,
  extraLink,
  children,
}: {
  title: string
  caption: string
  /** The full list's total; undefined while it loads. */
  count: number | undefined
  /** What the count leaves out, said right after it. */
  note?: ReactNode
  href: string
  pending: boolean
  error: boolean
  /** Said when the bucket has no rows; undefined when other rows fill it. */
  empty: string | undefined
  extraLink?: ReactNode
  children: ReactNode
}) {
  // A zero over rows of another kind (property changes under no anomalies)
  // would contradict them, so the count and its link step aside.
  const shown = count !== undefined && (count > 0 || empty !== undefined) ? count : undefined
  // An empty list is one line, "Undocumented 0 · none", with no link to a
  // list that has nothing in it, rather than a block of its own.
  const isEmpty = !error && !pending && count === 0 && !!empty
  return (
    <section aria-label={title} className="px-4 py-3">
      {/* Stacked below sm: title and count, then the hint at full width, then
          the links, instead of squeezing the hint into a narrow column. */}
      <div className="flex flex-col gap-y-0.5 sm:flex-row sm:flex-wrap sm:items-baseline sm:gap-x-2">
        <h3 className="text-body-sm font-semibold">
          {title}
          {shown !== undefined && (
            <span className="tnum ml-1.5 text-fg-tertiary">{formatNumber(shown)}</span>
          )}
        </h3>
        {note}
        <span className="text-caption text-fg-tertiary sm:min-w-60 sm:flex-1">
          {isEmpty ? empty : caption}
        </span>
        {extraLink}
        {shown !== undefined && !isEmpty && (
          <PanelLink to={href}>
            View all<span className="sr-only"> {title}</span>
          </PanelLink>
        )}
      </div>
      <div className={cn('divide-y border-border-subtle', !isEmpty && 'mt-1')}>
        {error ? (
          <div className="py-1 text-body-sm text-fg-tertiary">Could not load this list.</div>
        ) : pending ? (
          <Skeleton className="h-5 w-2/3" />
        ) : isEmpty ? null : (
          children
        )}
      </div>
    </section>
  )
}

function DriftRow({ drift, href }: { drift: PropertyDrift; href: string }) {
  const sentence = propertyDriftSentence(drift)
  return (
    <Link to={href} className={rowClass}>
      <Dot tone={drift.kind === 'missing_required' ? 'danger' : 'warning'} size={7} />
      <span className="flex-1 truncate text-body-sm font-medium" title={sentence}>
        {sentence}
      </span>
      <span className="hidden shrink-0 text-caption sm:inline text-fg-tertiary">
        found {formatRelativeTime(drift.detected_at)}
      </span>
    </Link>
  )
}
