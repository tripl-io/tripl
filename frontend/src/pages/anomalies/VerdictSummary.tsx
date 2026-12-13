import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'

import { eventMetricsApi } from '@/api/eventMetrics'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { getMonitoringPath } from '@/lib/monitoring'
import { signalScopeLabel, unnamedScopeLabel } from '@/lib/signalScope'
import { formatPrecision, verdictSummaryLine } from '@/lib/signalVerdict'
import { signalVerdictSummaryKey } from '@/lib/queryKeys'
import type { SignalVerdictScopeSummary } from '@/types'

const SUMMARY_DAYS = 30

/** The scopes the monitoring drilldown has a page for; the rest are plain text. */
function scopeHref(slug: string, scope: SignalVerdictScopeSummary): string | undefined {
  switch (scope.scope_type) {
    case 'project_total':
    case 'event_type':
    case 'event':
    case 'metric':
      return getMonitoringPath(slug, scope)
    default:
      return undefined
  }
}

function ScopeCell({ slug, scope }: { slug: string; scope: SignalVerdictScopeSummary }) {
  const label = signalScopeLabel(scope)
  const href = scopeHref(slug, scope)
  const text = label ?? <span className="italic text-fg-tertiary">{unnamedScopeLabel(scope)}</span>
  return href ? <Link to={href}>{text}</Link> : <>{text}</>
}

/**
 * One muted line under the rollup: how the verdicts given on the last 30 days of
 * signals came out, and, behind "By scope", which scopes the detector got wrong
 * most. Silent while loading, on a failure and when nobody has given a verdict:
 * it is context for the page, never a state of its own.
 */
export function VerdictSummary({ slug }: { slug: string | undefined }) {
  const [open, setOpen] = useState(false)
  const query = useQuery({
    queryKey: signalVerdictSummaryKey(slug, SUMMARY_DAYS),
    queryFn: () => eventMetricsApi.getSignalVerdictSummary(slug!, SUMMARY_DAYS),
    enabled: !!slug,
    meta: SILENT_ERROR_META,
  })
  const summary = query.data
  if (!slug || !summary || summary.total === 0) return null

  return (
    <Collapsible open={open} onOpenChange={setOpen} data-testid="verdict-summary">
      <div className="flex flex-wrap items-baseline gap-x-3 text-caption text-fg-tertiary">
        <span>{verdictSummaryLine(summary)}</span>
        {summary.scopes.length > 0 && (
          <CollapsibleTrigger className="text-accent hover:underline">
            {open ? 'Hide scopes' : 'By scope'}
          </CollapsibleTrigger>
        )}
      </div>
      <CollapsibleContent>
        <Table className="mt-2">
          <TableHeader>
            <TableRow>
              <TableHead>Scope</TableHead>
              <TableHead className="text-right">Real</TableHead>
              <TableHead className="text-right">False positive</TableHead>
              <TableHead className="text-right">Expected</TableHead>
              <TableHead className="text-right">Tracking bug</TableHead>
              <TableHead className="text-right">Precision</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {summary.scopes.map((scope) => (
              <TableRow key={`${scope.scope_type}:${scope.scope_ref}:${scope.scan_config_id ?? ''}`}>
                <TableCell>
                  <ScopeCell slug={slug} scope={scope} />
                </TableCell>
                <TableCell className="tnum text-right">{scope.counts.real_issue}</TableCell>
                <TableCell className="tnum text-right">{scope.counts.false_positive}</TableCell>
                <TableCell className="tnum text-right">{scope.counts.expected}</TableCell>
                <TableCell className="tnum text-right">{scope.counts.tracking_bug}</TableCell>
                <TableCell className="tnum text-right">{formatPrecision(scope.precision)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        {summary.scopes_total > summary.scopes.length && (
          <p className="mt-1 text-caption text-fg-tertiary">
            Showing the {summary.scopes.length} worst of {summary.scopes_total} scopes.
          </p>
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}
