import { Link } from 'react-router-dom'
import { GitCompare, History, Plus } from 'lucide-react'

import { EmptyState } from '@/components/empty-state'
import { Panel } from '@/components/settings/kit'
import { Button } from '@/components/ui/button'
import { formatRelativeTime } from '@/lib/datetime'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'
import type { PlanBranchSummary } from '@/types'
import { isLandedBranch } from '../branchMeta'

/** Main's pane. With no working branch it teaches the flow and offers the
 * first one; otherwise it says what merged last and what waits for review,
 * and links the plan history. */
export function MainBranchPane({
  slug,
  main,
  branches,
  onNewBranch,
}: {
  slug: string
  main: PlanBranchSummary
  branches: PlanBranchSummary[]
  onNewBranch?: () => void
}) {
  const working = branches.filter((b) => b.kind !== 'main' && !isLandedBranch(b))
  const awaitingList = working.filter((b) => b.status === 'ready_for_review')
  const awaiting = awaitingList.length
  const lastMerged = branches
    .filter((b) => b.kind !== 'main' && b.status === 'merged' && b.merged_at)
    .sort((a, b) => (b.merged_at ?? '').localeCompare(a.merged_at ?? ''))[0]
  if (working.length === 0) {
    return (
      <Panel title={main.name} subtitle="The live production plan">
        <EmptyState
          icon={GitCompare}
          title="Propose plan changes safely"
          description="Create a branch, edit events on it, get a review, then merge: every change merges here, into the live plan."
          action={
            onNewBranch ? (
              <Button size="lg" onClick={onNewBranch}>
                <Plus aria-hidden="true" />
                Create a branch
              </Button>
            ) : undefined
          }
        />
      </Panel>
    )
  }
  return (
    <Panel title={main.name} subtitle="The live production plan">
      <div className="flex flex-col gap-2 px-4 py-4 text-body-sm text-fg-tertiary">
        <p>This is the default branch: every change merges here. Select a branch to review its changes.</p>
        <ul className="flex flex-col gap-1 text-caption">
          {lastMerged ? (
            <li>
              Last merged:{' '}
              <Link
                to={projectPath(currentOrgSlug(), slug, `/branches/${lastMerged.id}`)}
                className="mono hover:underline text-fg"
              >
                {lastMerged.name}
              </Link>{' '}
              · {formatRelativeTime(lastMerged.merged_at!)}
            </li>
          ) : null}
          <li>
            {countOf(working.length, 'open branch', 'open branches')}
            {awaiting > 0 ? `, ${awaiting} awaiting review` : ''}
          </li>
        </ul>
        {awaitingList.length > 0 && (
          <div className="mt-2" data-testid="main-awaiting-review">
            <h3 className="mb-1 text-caption font-medium text-fg-secondary">Awaiting review</h3>
            <ul className="flex flex-col divide-y divide-border-subtle">
              {awaitingList.slice(0, 8).map((b) => (
                <li key={b.id} className="flex items-center justify-between gap-2 py-1.5">
                  <Link
                    to={projectPath(currentOrgSlug(), slug, `/branches/${b.id}`)}
                    className="mono min-w-0 truncate hover:underline text-fg"
                  >
                    {b.name}
                  </Link>
                  <span className="shrink-0 text-caption">{formatRelativeTime(b.updated_at)}</span>
                </li>
              ))}
            </ul>
            {awaitingList.length > 8 && (
              <p className="mt-1 text-caption">and {awaitingList.length - 8} more in the list</p>
            )}
          </div>
        )}
        <Link
          to={projectPath(currentOrgSlug(), slug, '/history')}
          className="inline-flex w-fit items-center gap-1 text-caption font-medium hover:underline text-accent"
        >
          <History className="size-3" aria-hidden="true" />
          View plan history
        </Link>
      </div>
    </Panel>
  )
}
