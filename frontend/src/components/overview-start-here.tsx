import { Link } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { Skeleton } from '@/components/ui/skeleton'
import { Panel } from '@/components/settings/kit'
import { settingsPath } from '@/lib/activeOrg'
import { currentOrgSlug, getAlertingPath, projectPath } from '@/lib/navigation'
import type { StartHereAction } from '@/lib/startHere'

function hrefFor(slug: string, target: StartHereAction['target']): string {
  switch (target.kind) {
    case 'source':
      return settingsPath(`/settings/data-sources/${target.sourceId}`)
    case 'sources':
      return settingsPath('/settings/data-sources')
    case 'scans':
      return projectPath(currentOrgSlug(), slug, '/scans')
    case 'alerting':
      return getAlertingPath(slug)
    case 'incident':
      return getAlertingPath(slug, { incidentId: target.incidentId })
    case 'anomalies':
      return projectPath(currentOrgSlug(), slug, '/anomalies')
    case 'review':
      return projectPath(currentOrgSlug(), slug, '/events/review')
  }
}

/** Up to three prioritised actions with one line of why; nothing when none apply. */
export function OverviewStartHere({ slug, actions }: { slug: string; actions: StartHereAction[] }) {
  if (actions.length === 0) return null
  return (
    <Panel title="Start here" subtitle="What needs you first, most urgent at the top.">
      <ol className="m-0 list-none divide-y border-border-subtle p-0">
        {actions.map((action, index) => (
          <li key={action.id} className="flex flex-wrap items-center hover:bg-[var(--surface-hover)]">
            {action.pending ? (
              <div
                className="flex min-w-0 flex-1 items-center gap-3 px-4 py-2.5"
                aria-busy="true"
                aria-label={action.label}
              >
                <span className="w-4 shrink-0 text-caption font-medium text-fg-tertiary">{index + 1}</span>
                <span className="min-w-0 flex-1 space-y-1.5">
                  <Skeleton className="h-4 w-48 max-w-full" />
                  <Skeleton className="h-3 w-72 max-w-full" />
                </span>
              </div>
            ) : (
            <Link
              to={hrefFor(slug, action.target)}
              className="flex min-w-0 flex-1 items-center gap-3 px-4 py-2.5 text-inherit no-underline"
            >
              <span className="w-4 shrink-0 text-caption font-medium text-fg-tertiary">{index + 1}</span>
              <span className="min-w-0 flex-1">
                <span className="block text-body-sm font-medium">{action.label}</span>
                <span className="block text-caption text-fg-tertiary">{action.why}</span>
              </span>
              <ArrowRight className="size-3.5 shrink-0 text-fg-tertiary" aria-hidden="true" />
            </Link>
            )}
            {action.secondary && (
              <Link
                to={hrefFor(slug, action.secondary.target)}
                className="shrink-0 whitespace-nowrap py-2.5 pl-11 pr-4 text-caption sm:pl-4 text-fg-secondary underline-offset-2 hover:underline"
              >
                {action.secondary.label}
              </Link>
            )}
          </li>
        ))}
      </ol>
    </Panel>
  )
}
