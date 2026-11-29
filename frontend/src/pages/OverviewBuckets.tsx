import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { reconciliationApi } from '@/api/reconciliation'
import { propertyDriftsApi, type PropertyDrift } from '@/api/propertyDrifts'
import { Dot } from '@/components/primitives/dot'
import { Panel } from '@/components/settings/kit'
import { Skeleton } from '@/components/ui/skeleton'
import { DEAD_EVENT_DAYS } from '@/lib/coverage'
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
import { SignalRow } from './OverviewSignalRow'

/** Rows a bucket shows before its "View all" link takes over. */
const BUCKET_ROWS = 5
/** Of those, the rows held for broken properties when there are some. */
const DRIFT_ROWS = 2

const linkClass =
  'rounded-md px-2 py-1 text-body-sm no-underline transition-colors hover:bg-[var(--surface-hover)] text-accent'
const rowClass =
  'flex min-h-(--row-h) items-center gap-2 py-1 no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit'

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
    case 'type_change': {
      const { expected_type: from, observed_type: to } = drift.detail
      return from && to
        ? `Property ${drift.variable_name} changed type from ${from} to ${to}`
        : `Property ${drift.variable_name} changed type`
    }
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
  const dead = deadQuery.data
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
    dead?.total === 0 &&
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
            undocumented={shadow?.total}
            missing={dead?.total}
            changed={signalsError ? undefined : signals.length}
            brokenProperties={driftTotal}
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
              <span className="flex-1 truncate text-body-sm font-medium" title={item.event_name}>
                {item.event_name}
              </span>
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
          count={dead?.total}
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
              <span className="flex-1 truncate text-body-sm font-medium" title={item.name}>
                {item.name}
              </span>
              <span className="hidden shrink-0 text-caption sm:inline text-fg-tertiary">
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
              <Link to={propertiesPath} className={linkClass}>
                {countOf(driftTotal, 'property change', 'property changes')}
              </Link>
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
 * The one line over the buckets: their counts, or that nothing disagrees. A
 * list that failed to load is left out of the line rather than guessed.
 */
function BucketsSummary({
  loading,
  undocumented,
  missing,
  changed,
  brokenProperties,
}: {
  loading: boolean
  undocumented: number | undefined
  missing: number | undefined
  changed: number | undefined
  brokenProperties: number | undefined
}) {
  if (loading) return <span>Comparing the tracking plan with your warehouse…</span>
  const counts = [undocumented, missing, changed, brokenProperties]
  if (counts.every((count) => count === 0)) {
    return <span>Nothing undocumented, missing or changed sharply.</span>
  }
  const parts: string[] = []
  if (undocumented !== undefined) {
    parts.push(countOf(undocumented, 'undocumented event', 'undocumented events'))
  }
  if (missing !== undefined) parts.push(countOf(missing, 'missing event', 'missing events'))
  if (changed !== undefined) parts.push(`${formatNumber(changed)} changed sharply`)
  if (brokenProperties) {
    parts.push(countOf(brokenProperties, 'property change', 'property changes'))
  }
  return <span>{parts.join(' · ')}</span>
}

function Bucket({
  title,
  caption,
  count,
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
  return (
    <section aria-label={title} className="px-4 py-3">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <h3 className="text-body-sm font-semibold">
          {title}
          {shown !== undefined && (
            <span className="tnum ml-1.5 text-fg-tertiary">{formatNumber(shown)}</span>
          )}
        </h3>
        <span className="flex-1 text-caption text-fg-tertiary">{caption}</span>
        {extraLink}
        {shown !== undefined && (
          <Link to={href} className={linkClass}>
            View all ({formatNumber(shown)})
          </Link>
        )}
      </div>
      <div className="mt-1 divide-y border-border-subtle">
        {error ? (
          <div className="py-1 text-body-sm text-fg-tertiary">Could not load this list.</div>
        ) : pending ? (
          <Skeleton className="h-5 w-2/3" />
        ) : count === 0 && empty ? (
          <div className="py-1 text-body-sm text-fg-tertiary">{empty}</div>
        ) : (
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
