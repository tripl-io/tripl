import { Link } from 'react-router-dom'
import { Chip } from '@/components/primitives/chip'
import { Panel } from '@/components/settings/kit'
import { useMyBranchReviews } from '@/hooks/useMyBranchReviews'
import { formatRelativeTime } from '@/lib/datetime'
import { STATUS_LABEL, STATUS_TONE } from '@/lib/branchStatus'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'

const ROWS = 8
/** The backend reminds at this age; the chip says the same thing on screen. */
const OVERDUE_SECONDS = 3 * 24 * 3600

/**
 * "Waiting on you" on Home: plan-branch reviews asked of the reader across
 * all their projects, oldest request first. Rendered only when there is
 * something to review, so a reader with nothing pending sees no empty block.
 */
export function OverviewWaitingOnYou({ currentSlug }: { currentSlug: string }) {
  const { data } = useMyBranchReviews()
  if (!data || data.items.length === 0) return null
  const org = currentOrgSlug()
  const hidden = data.total - Math.min(data.items.length, ROWS)

  return (
    <Panel
      title="Waiting on you"
      subtitle="Plan branches you were asked to review, oldest request first."
    >
      <div className="p-4">
        <ul className="divide-y border-border-subtle" aria-label="Waiting on you">
          {data.items.slice(0, ROWS).map((item) => (
            <li key={item.branch_id}>
              <Link
                to={projectPath(org, item.project_slug, `/branches/${item.branch_id}`)}
                className="flex min-h-(--row-h) items-center gap-2 py-1 no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit"
              >
                <span className="mono flex-1 truncate text-body-sm font-medium" title={item.branch_name}>
                  {item.branch_name}
                </span>
                <Chip tone={STATUS_TONE[item.status]} size="xs" className="shrink-0">
                  {STATUS_LABEL[item.status]}
                </Chip>
                <span className="hidden shrink-0 text-caption sm:inline text-fg-tertiary">
                  {item.project_slug === currentSlug ? null : `${item.project_name} · `}
                  {item.author ? `by ${item.author.name || item.author.email}` : 'no author'}
                </span>
                {item.can_approve ? null : (
                  <Chip tone="neutral" size="xs" className="shrink-0">
                    View only
                  </Chip>
                )}
                {item.waiting_seconds >= OVERDUE_SECONDS ? (
                  <Chip tone="danger" size="xs" className="shrink-0">
                    {`Waiting ${formatWait(item.waiting_seconds)}`}
                  </Chip>
                ) : (
                  <span className="shrink-0 text-caption text-fg-tertiary">
                    {`Asked ${formatRelativeTime(item.requested_at)}`}
                  </span>
                )}
              </Link>
            </li>
          ))}
        </ul>
        {hidden > 0 ? (
          <p className="pt-2 text-caption text-fg-tertiary">
            {`${countOf(hidden, 'more review', 'more reviews')} not shown.`}
          </p>
        ) : null}
      </div>
    </Panel>
  )
}

function formatWait(seconds: number): string {
  return countOf(Math.floor(seconds / 86400), 'day', 'days')
}
