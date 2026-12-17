import { Link } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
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
          <li key={action.id}>
            <Link
              to={hrefFor(slug, action.target)}
              className="flex items-center gap-3 px-4 py-2.5 text-inherit no-underline hover:bg-[var(--surface-hover)]"
            >
              <span className="w-4 shrink-0 text-caption font-medium text-fg-tertiary">{index + 1}</span>
              <span className="min-w-0 flex-1">
                <span className="block text-body-sm font-medium">{action.label}</span>
                <span className="block text-caption text-fg-tertiary">{action.why}</span>
              </span>
              <ArrowRight className="size-3.5 shrink-0 text-fg-tertiary" aria-hidden="true" />
            </Link>
          </li>
        ))}
      </ol>
    </Panel>
  )
}
