import { useState } from 'react'

import type { BranchTransferMode } from '@/api/planBranches'
import { usePageTitle } from '@/components/shell-chrome-context'
import { Panel } from '@/components/settings/kit'
import { EntityNotFound } from '@/components/states'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { useCanWriteProject } from '@/lib/permissions'
import { getErrorMessage } from '@/lib/utils'
import type {
  PlanBranchDiffSummary,
  PlanBranchSummary,
  PlanBranchTransitionAction,
} from '@/types'
import {
  type DiffLoad,
  behindNote,
  describeBranchActionError,
} from './branchDiffModel'
import { BranchImpactPanel } from './BranchImpactPanel'
import { CommentsPanel, ImplementationTicketsPanel } from './BranchSidePanels'
import { ConflictsPanel } from './ConflictsPanel'
import { MergedEventSheet } from './MergedEventSheet'
import { ReleaseScorecardPanel } from './ReleaseScorecardPanel'
import { TransferChangesDialog } from './TransferChangesDialog'
import { UpdateFromMainDialog } from './UpdateFromMainDialog'
import { useTransferSelection } from './useTransferSelection'
import { BranchChangesPanel } from './detail-parts/BranchChangesPanel'
import { BranchSummaryPanel } from './detail-parts/BranchSummaryPanel'
import { MainBranchPane } from './detail-parts/MainBranchPane'
import {
  type Confirm,
  computeApprovalQuota,
  computePrimaryAction,
  getBranchActionLabel,
  useBranchDetailActions,
} from './detail-parts/useBranchDetailActions'

interface BranchDetailProps {
  slug: string
  branch: PlanBranchSummary | null
  /** The route named a branch the list does not have — deleted, or never
   * existed. Said out loud rather than silently showing main. */
  notFound: boolean
  diff: PlanBranchDiffSummary | undefined
  diffLoad: DiffLoad
  confirm: Confirm
  /** Every branch of the project, for main's pane: what merged last and what
   * waits for review. */
  branches: PlanBranchSummary[]
  /** Opens the New branch dialog; omitted for a viewer. */
  onNewBranch?: () => void
}

export function BranchDetail({
  slug,
  branch,
  notFound,
  diff,
  diffLoad,
  confirm,
  branches,
  onNewBranch,
}: BranchDetailProps) {
  if (notFound) {
    // The shared not-found state (#237): no red, no retry, one way back.
    return (
      <EntityNotFound
        title="Branch not found"
        description="This branch no longer exists: it may have been deleted."
        back={{ to: projectPath(currentOrgSlug(), slug, '/branches'), label: 'Back to main' }}
        className="rounded-card border border-border bg-surface"
      />
    )
  }

  if (!branch) {
    return (
      <Panel title="Branch">
        <p className="px-4 py-7 text-center text-body-sm text-fg-tertiary">
          Select a branch to review its diff.
        </p>
      </Panel>
    )
  }

  if (branch.kind === 'main') {
    return <MainBranchPane slug={slug} main={branch} branches={branches} onNewBranch={onNewBranch} />
  }

  // Keyed by branch so mutation error state doesn't leak across selections.
  return (
    <FeatureBranchDetail
      key={branch.id}
      slug={slug}
      branch={branch}
      diff={diff}
      diffLoad={diffLoad}
      confirm={confirm}
    />
  )
}

interface FeatureBranchDetailProps {
  slug: string
  branch: PlanBranchSummary
  diff: PlanBranchDiffSummary | undefined
  diffLoad: DiffLoad
  confirm: Confirm
}

function FeatureBranchDetail({ slug, branch, diff, diffLoad, confirm }: FeatureBranchDetailProps) {
  const canWrite = useCanWriteProject()
  // The top bar's last crumb: "Plan › Plan branches › <name>".
  usePageTitle(branch.name)
  // "Update from main": opened from the behind note and, when the merge
  // would refuse, from the merge button.
  const [updateOpen, setUpdateOpen] = useState(false)
  // "Move/Copy to branch…": the ticked rows and the dialog's mode (null: shut).
  const transferSelection = useTransferSelection(diff)
  const [transferMode, setTransferMode] = useState<BranchTransferMode | null>(null)

  const {
    user,
    usersById,
    onThisBranch,
    mergedAt,
    reviewerPicker,
    setReviewerPicker,
    mergedTarget,
    openMergedPreview,
    resolveMergedPreview,
    closeMergedPreview,
    ticket,
    detail,
    policy,
    conflicts,
    actionMut,
    deleteMut,
    revertMut,
    visibleEntries,
    housekeepingEntries,
    renamedTo,
    renamedEntityId,
    revertBlockedBy,
    behind,
    counts,
    handleRevert,
    handleDelete,
    handleMerge,
    handleAction,
  } = useBranchDetailActions({ slug, branch, diff, diffLoad, confirm })

  const {
    approvalsCount,
    staleApprovals,
    lostAccessApprovals,
    requiredApprovals,
    selfApprovalBlocked,
    myApproval,
    approvedByMe,
  } = computeApprovalQuota(detail, policy, branch, user)

  const actionError = actionMut.isError ? describeBranchActionError(actionMut.error) : null
  // While the diff is in flight there is nothing on screen to review, and the
  // merge's variable-deletion warning reads `removedVariables` from that same
  // diff, so a Merge clicked now would skip it. Hold the verdict buttons
  // (approve, request changes) and Merge until the diff has settled; the
  // housekeeping transitions (submit, reopen, close) do not read it and stay
  // live. An error is not "pending": the backend is the authority on the
  // merge, so a diff that failed to load must not lock the branch.
  const diffLoading = diffLoad.status === 'pending'
  // Approve is the one action that can change nothing visible: on an already
  // `approved` branch it only restamps the approval's plan_hash, so the status
  // chip, the counts and the button row all render identically before and
  // after. A 200 that repaints zero pixels is indistinguishable from a dead
  // button — which is how it was reported. Say it happened.
  const actionSuccess =
    actionMut.isSuccess && actionMut.variables === 'approve'
      ? 'Approved against the branch as it stands now.'
      : null
  const landed = branch.status === 'merged' || branch.status === 'closed'
  // Rows can be copied off a closed branch (only moved off an open one) and
  // off nothing merged: its changes are on main already.
  const canTransfer = canWrite && branch.status !== 'merged'
  // What main's newer changes mean for this branch, from the conflicts answer:
  // nothing, safe, overlapping, or a merge that would refuse.
  const note = landed ? ({ kind: 'none' } as const) : behindNote(conflicts, behind)
  const neutralNote = note.kind === 'safe' || note.kind === 'moved'
  // Not for a base older than complete merge baselines: the update always
  // refuses those, so offering it would be a dead end (the note says why).
  const canUpdateFromMain =
    canWrite && !landed && conflicts?.behind === true && conflicts.updatable !== false
  // The merge refuses non-field conflicts outright; updating from main is
  // what clears them, so the merge button leads there instead.
  const mergeNeedsUpdate =
    canUpdateFromMain &&
    (conflicts?.merge_blocked === true ||
      (conflicts?.entities ?? []).some((entity) => entity.entity_type !== 'event_type'))
  // A review of nothing wastes a reviewer's time. Only from a settled
  // diff: an unloaded one is not "empty".
  const emptyBranch = diffLoad.status === 'success' && counts.total === 0
  const reasons: Partial<Record<PlanBranchTransitionAction, string>> = {}
  if (selfApprovalBlocked) reasons.approve = "Authors can't approve their own branch (merge policy)."
  if (emptyBranch) reasons.submit = 'Make at least one change on this branch first.'
  const primaryAction = computePrimaryAction(branch.status, approvedByMe)
  const actionLabel = (action: PlanBranchTransitionAction) =>
    getBranchActionLabel(action, branch.status, myApproval)

  return (
    // min-w-0 completes the `minmax(0,1fr)` on the parent grid track: capping
    // the TRACK's minimum lets the column be narrower than its content, but a
    // grid ITEM still defaults to `min-width:auto` and would overflow the track
    // instead of shrinking. Both are needed for the page to stop widening.
    <div className="flex min-w-0 flex-col gap-3">
      <BranchSummaryPanel
        slug={slug}
        branch={branch}
        detail={detail}
        policy={policy}
        conflicts={conflicts}
        usersById={usersById}
        ticket={ticket}
        canWrite={canWrite}
        onThisBranch={onThisBranch}
        landed={landed}
        diffLoad={diffLoad}
        diffLoading={diffLoading}
        counts={counts}
        approvalsCount={approvalsCount}
        staleApprovals={staleApprovals}
        lostAccessApprovals={lostAccessApprovals}
        requiredApprovals={requiredApprovals}
        emptyBranch={emptyBranch}
        note={note}
        neutralNote={neutralNote}
        canUpdateFromMain={canUpdateFromMain}
        mergeNeedsUpdate={mergeNeedsUpdate}
        reasons={reasons}
        primaryAction={primaryAction}
        actionLabel={actionLabel}
        reviewerPicker={reviewerPicker}
        onReviewerPickerChange={setReviewerPicker}
        isActionPending={actionMut.isPending}
        isDeletePending={deleteMut.isPending}
        actionError={actionError}
        deleteErrorMessage={deleteMut.isError ? getErrorMessage(deleteMut.error) : null}
        actionSuccess={actionSuccess}
        onDelete={handleDelete}
        onOpenUpdate={() => setUpdateOpen(true)}
        onMerge={handleMerge}
        onAction={handleAction}
        onSubmitForReview={() => actionMut.mutate('submit')}
      />

      {/* Mounted for any open branch a writer sees, not only while it is
          behind: the update's own success makes it not behind, and the dialog
          must not vanish under the click that did it. */}
      {canWrite && !landed ? (
        <UpdateFromMainDialog
          slug={slug}
          branch={branch}
          open={updateOpen}
          onOpenChange={setUpdateOpen}
        />
      ) : null}

      {canTransfer ? (
        <TransferChangesDialog
          slug={slug}
          branch={branch}
          entries={transferSelection.entries}
          renamePairs={transferSelection.renamePairs}
          mode={transferMode ?? 'move'}
          open={transferMode !== null}
          onOpenChange={(open) => {
            if (!open) setTransferMode(null)
          }}
          onDone={transferSelection.clear}
        />
      ) : null}

      <ImplementationTicketsPanel slug={slug} branch={branch} mergedAt={mergedAt} />

      <ReleaseScorecardPanel slug={slug} branch={branch} />

      {/* Straight under the summary, where the "main has moved on" note that
          links here sits, rather than below every change row. */}
      <div id="branch-conflicts" className="scroll-mt-4">
        <ConflictsPanel slug={slug} branch={branch} />
      </div>

      <BranchChangesPanel
        slug={slug}
        branch={branch}
        diffLoad={diffLoad}
        visibleEntries={visibleEntries}
        housekeepingEntries={housekeepingEntries}
        renamedTo={renamedTo}
        renamedEntityId={renamedEntityId}
        revertBlockedBy={revertBlockedBy}
        landed={landed}
        canWrite={canWrite}
        canTransfer={canTransfer}
        isReverting={revertMut.isPending}
        revertErrorMessage={revertMut.isError ? getErrorMessage(revertMut.error) : null}
        transferSelection={transferSelection}
        onRevert={handleRevert}
        onPreviewMerged={openMergedPreview}
        onTransfer={setTransferMode}
      />

      {!landed ? (
        <MergedEventSheet
          slug={slug}
          branchId={branch.id}
          target={mergedTarget}
          onClose={closeMergedPreview}
          onResolved={resolveMergedPreview}
          onShowConflicts={() => {
            closeMergedPreview()
            // After the sheet's focus trap lets go of the page.
            window.setTimeout(
              () => document.getElementById('branch-conflicts')?.scrollIntoView({ block: 'start' }),
              0,
            )
          }}
          onUpdateFromMain={
            canUpdateFromMain
              ? () => {
                  closeMergedPreview()
                  setUpdateOpen(true)
                }
              : undefined
          }
        />
      ) : null}

      {/* What the branch's deletes, deprecations and renames touch downstream
          (#257), under the changes themselves: listed first, one property's 54
          dependents pushed the changes off the screen. Warn only; it never
          gates the merge. */}
      {!landed && (
        <div id="branch-impact" className="scroll-mt-4">
          <BranchImpactPanel slug={slug} branchId={branch.id} />
        </div>
      )}

      <CommentsPanel slug={slug} branchId={branch.id} usersById={usersById} />
    </div>
  )
}
