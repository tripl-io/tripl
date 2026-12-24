import { Skeleton } from '@/components/ui/skeleton'
import { Panel } from '@/components/settings/kit'
import { countOf } from '@/lib/plural'
import { getErrorMessage } from '@/lib/utils'
import type { MergePreviewTarget, PlanBranchSummary, PlanDiffEntry } from '@/types'
import { type DiffLoad, entryKey, entryRowKey } from '../branchDiffModel'
import { ChangeRow, HousekeepingFold } from '../ChangeRow'
import { TransferBar } from '../TransferBar'
import { transferableEntry } from '../branchTransferModel'
import type { useTransferSelection } from '../useTransferSelection'
import type { BranchTransferMode } from '@/api/planBranches'

interface BranchChangesPanelProps {
  slug: string
  branch: PlanBranchSummary
  diffLoad: DiffLoad
  visibleEntries: PlanDiffEntry[]
  housekeepingEntries: PlanDiffEntry[]
  renamedTo: Map<string, string>
  renamedEntityId: Map<string, string | null>
  revertBlockedBy: Map<string, PlanDiffEntry[]>
  landed: boolean
  canWrite: boolean
  canTransfer: boolean
  isReverting: boolean
  revertErrorMessage: string | null
  transferSelection: ReturnType<typeof useTransferSelection>
  onRevert: (entry: PlanDiffEntry, field?: string) => void
  onPreviewMerged: (target: MergePreviewTarget) => void
  onTransfer: (mode: BranchTransferMode) => void
}

export function BranchChangesPanel({
  slug,
  branch,
  diffLoad,
  visibleEntries,
  housekeepingEntries,
  renamedTo,
  renamedEntityId,
  revertBlockedBy,
  landed,
  canWrite,
  canTransfer,
  isReverting,
  revertErrorMessage,
  transferSelection,
  onRevert,
  onPreviewMerged,
  onTransfer,
}: BranchChangesPanelProps) {
  return (
    <Panel
      title="Changes"
      subtitle={
        diffLoad.status === 'success'
          ? countOf(visibleEntries.length, 'change', 'changes')
          : diffLoad.status === 'pending'
            ? 'loading'
            : 'unavailable'
      }
      subtitleTone={diffLoad.status === 'error' ? 'danger' : undefined}
    >
      {diffLoad.status !== 'success' ? (
        // The empty state is a settled answer, so it waits for one: while the
        // request is in flight the card says so instead.
        diffLoad.status === 'pending' ? (
          // Bars, not a second "Loading changes…": the strip above carries
          // the words and the live region.
          <div aria-hidden="true" className="space-y-2.5 px-4 py-4">
            <Skeleton className="h-4 w-3/5" />
            <Skeleton className="h-4 w-4/5" />
            <Skeleton className="h-4 w-2/5" />
          </div>
        ) : (
          <DiffLoadNotice load={diffLoad} className="px-4 py-7 text-center text-body-sm" />
        )
      ) : visibleEntries.length === 0 ? (
        <div className="px-4 py-7 text-center text-body-sm text-fg-tertiary">
          <p>No changes in this branch.</p>
          {/* The way forward from an empty branch. */}
          {!landed && canWrite ? (
            <p className="mt-1 text-caption">
              Work on this branch and edit events: each change appears here for review.
            </p>
          ) : null}
        </div>
      ) : (
        <div>
          {visibleEntries.map((entry) => {
            const key = entryKey(entry.entity_type, entry.parent, entry.name)
            return (
              <ChangeRow
                key={entryRowKey(entry)}
                slug={slug}
                branchId={branch.id}
                entry={entry}
                renamedTo={renamedTo.get(key)}
                renamedEntityId={renamedEntityId.get(key)}
                // A viewer's Edit only led to a form that refuses to save;
                // "Open event" stays.
                editable={!landed && canWrite}
                onRevert={canWrite ? onRevert : undefined}
                revertBlockedBy={revertBlockedBy.get(entryRowKey(entry))}
                reverting={isReverting}
                onPreviewMerged={landed ? undefined : onPreviewMerged}
                selectable={canTransfer && transferableEntry(entry)}
                selected={transferSelection.isSelected(entry)}
                onToggleSelect={transferSelection.toggle}
              />
            )
          })}
        </div>
      )}
      {canTransfer ? (
        <TransferBar
          count={transferSelection.count}
          canMove={!landed}
          onTransfer={onTransfer}
          onClear={transferSelection.clear}
        />
      ) : null}
      {diffLoad.status === 'success' && housekeepingEntries.length > 0 ? (
        <HousekeepingFold entries={housekeepingEntries} />
      ) : null}
      {revertErrorMessage !== null ? (
        <p
          role="alert"
          className="border-t px-4 py-2.5 text-caption border-border-subtle text-danger"
        >
          {revertErrorMessage}
        </p>
      ) : null}
    </Panel>
  )
}

/** What the summary strip and the Changes card show in place of counts and
 * rows until the diff request settles. `live` marks the one
 * copy that announces to assistive tech; the other is for the eye only, so a
 * screen reader hears the change once. The Retry button rides with the error
 * wherever the notice is rendered — the reviewer should not have to look for it. */
export function DiffLoadNotice({
  load,
  live,
  className,
}: {
  load: DiffLoad
  live?: boolean
  className?: string
}) {
  if (load.status === 'pending') {
    return (
      <div
        role={live ? 'status' : undefined}
        aria-live={live ? 'polite' : undefined}
        className={className ?? 'flex items-center gap-3'}
      >
        <span className="sr-only">Loading changes…</span>
        <Skeleton aria-hidden="true" className="h-4 w-16" />
        <Skeleton aria-hidden="true" className="h-4 w-16" />
        <Skeleton aria-hidden="true" className="h-4 w-16" />
      </div>
    )
  }
  return (
    <p
      role={live ? 'alert' : undefined}
      className={className ?? 'text-caption'}
      style={{ color: 'var(--danger)' }}
    >
      Could not load the changes: {getErrorMessage(load.error)}{' '}
      <button type="button" onClick={load.retry} className="font-medium underline">
        Retry
      </button>
    </p>
  )
}
