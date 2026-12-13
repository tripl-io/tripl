import { useMemo, useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

import { anomalySettingsApi } from '@/api/anomalySettings'
import { Button } from '@/components/ui/button'
import { NativeSelect } from '@/components/settings/kit'
import { Badge } from '@/components/ui/badge'
import { formatDateTime } from '@/lib/datetime'
import { getScopeMonitoringPath } from '@/lib/monitoring'
import { scopeTypeLabel, SCOPE_TYPE_LABELS } from '@/lib/dryRunSummary'
import { anomalyDryRunSignalsKey } from '@/lib/queryKeys'
import { getErrorMessage } from '@/lib/utils'
import type { AnomalySettingsDryRunSignal } from '@/types'

const PAGE_SIZE = 50

const VERDICT_LABELS: Record<string, string> = {
  expected: 'Expected',
  tracking_bug: 'Tracking bug',
  false_positive: 'False positive',
  real_issue: 'Real issue',
  none: 'No verdict',
}

function SignalRow({ slug, signal }: { slug: string; signal: AnomalySettingsDryRunSignal }) {
  const name = signal.scope_name ?? signal.scope_ref
  const href = getScopeMonitoringPath(slug, signal)
  const label = `${scopeTypeLabel(signal.scope_type)} · ${name}`
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b px-3 py-2 text-body-sm last:border-b-0">
      {href ? (
        <Link
          to={href}
          state={{ annotateBucket: signal.bucket }}
          className="min-w-0 flex-1 truncate font-medium hover:underline"
        >
          {label}
        </Link>
      ) : (
        <span className="min-w-0 flex-1 truncate font-medium">{label}</span>
      )}
      <span className="text-fg-tertiary">{formatDateTime(signal.bucket)}</span>
      <span className="tabular-nums">
        {signal.direction === 'drop' ? 'Drop' : 'Spike'}: {Math.round(signal.actual_count)} vs{' '}
        {Math.round(signal.expected_count)} expected
      </span>
      {signal.planned && <Badge variant="outline">Planned</Badge>}
      {signal.verdict && (
        <Badge variant={signal.verdict === 'real_issue' ? 'destructive' : 'outline'}>
          {VERDICT_LABELS[signal.verdict] ?? signal.verdict}
        </Badge>
      )}
    </li>
  )
}

/**
 * The signals one side of a dry run flags and the other does not, newest bucket
 * first, with verdict and scope-type filters. Read only once the run has ended:
 * the server writes the list when the run finishes.
 */
export function DryRunSignalList({
  slug,
  jobId,
  change,
}: {
  slug: string
  jobId: string
  change: 'appeared' | 'disappeared'
}) {
  const [verdict, setVerdict] = useState('')
  const [scopeType, setScopeType] = useState('')
  const filters = { change, verdict, scope_type: scopeType }

  const query = useInfiniteQuery({
    queryKey: anomalyDryRunSignalsKey(slug, jobId, filters),
    queryFn: ({ pageParam }) =>
      anomalySettingsApi.listDryRunSignals(slug, jobId, {
        change,
        verdict: verdict || undefined,
        scope_type: scopeType || undefined,
        cursor: pageParam || undefined,
        limit: PAGE_SIZE,
      }),
    initialPageParam: '',
    getNextPageParam: lastPage => lastPage.next_cursor ?? undefined,
  })

  const items = useMemo(() => query.data?.pages.flatMap(page => page.items) ?? [], [query.data])
  const total = query.data?.pages[0]?.total ?? 0

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-2 text-body-sm">
          <span aria-hidden="true">Verdict</span>
          <NativeSelect
            aria-label="Verdict"
            size="sm"
            value={verdict}
            onChange={setVerdict}
            options={[{ value: '', label: 'Any' }, ...Object.entries(VERDICT_LABELS).map(([value, label]) => ({ value, label }))]}
          />
        </div>
        <div className="flex items-center gap-2 text-body-sm">
          <span aria-hidden="true">Scope type</span>
          <NativeSelect
            aria-label="Scope type"
            size="sm"
            value={scopeType}
            onChange={setScopeType}
            options={[{ value: '', label: 'Any' }, ...Object.entries(SCOPE_TYPE_LABELS).map(([value, label]) => ({ value, label }))]}
          />
        </div>
        {query.data && (
          <span className="text-caption text-fg-tertiary">{total} shown by these filters</span>
        )}
      </div>

      {query.isError && (
        <p role="alert" className="text-body-sm text-destructive">
          Couldn&apos;t load the signals: {getErrorMessage(query.error)}
        </p>
      )}
      {query.isPending && <p className="text-body-sm text-fg-tertiary">Loading signals…</p>}
      {query.data && items.length === 0 && (
        <p className="text-body-sm text-fg-tertiary">No signals match.</p>
      )}
      {items.length > 0 && (
        <ul className="rounded-card border">
          {items.map((signal, index) => (
            <SignalRow
              key={`${signal.scope_type}:${signal.scope_ref}:${signal.bucket}:${index}`}
              slug={slug}
              signal={signal}
            />
          ))}
        </ul>
      )}
      {query.hasNextPage && (
        <Button
          variant="outline"
          size="sm"
          disabled={query.isFetchingNextPage}
          onClick={() => { void query.fetchNextPage() }}
        >
          {query.isFetchingNextPage ? 'Loading…' : 'Load more'}
        </Button>
      )}
    </div>
  )
}
