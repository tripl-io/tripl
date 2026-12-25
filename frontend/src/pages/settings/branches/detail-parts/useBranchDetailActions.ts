import { useCallback, useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { branchSettingsApi } from '@/api/branchSettings'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { useAuth } from '@/components/auth-context'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { useBranchContext } from '@/hooks/useBranch'
import type { useConfirm } from '@/hooks/useConfirm'
import { displayUser, useUsersById } from '@/hooks/useUsersById'
import { branchTicket } from '@/lib/branchTicket'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import {
  branchSettingsKey,
  myBranchReviewsKey,
  planBranchConflictsKey,
  planBranchDetailKey,
  planBranchDiffKey,
  planBranchesKey,
  projectMetaFieldsKey,
} from '@/lib/queryKeys'
import type {
  MergePreviewTarget,
  PlanBranchApproval,
  PlanBranchDetail,
  PlanBranchDiffSummary,
  PlanBranchStatus,
  PlanBranchSummary,
  PlanBranchTransitionAction,
  PlanDiffEntry,
  ProjectBranchSettings,
} from '@/types'
import {
  type ConfirmPrompt,
  type DiffLoad,
  entryRevertPrompt,
  entryRowKey,
  fieldRevertPrompt,
  isConflictRefusal,
  mergePrompt,
  pairedDiffCounts,
  revertOutcome,
  diffView,
  unknownMergePrompt,
} from '../branchDiffModel'
import { ACTION_LABEL } from '../branchMeta'
import {
  invalidateBranchCounts,
  invalidateBranchPlan,
  invalidateBranchReview,
  invalidateMainPlan,
} from '../branchQueryKeys'
import type { ReviewerPickerIntent } from '../BranchReviewers'
import { paramsWithTarget, targetFromParams } from '../mergedEventModel'

export type Confirm = ReturnType<typeof useConfirm>['confirm']

/** Mirror the backend gate: distinct non-null approvers, minus the author
 * when self-approval is blocked — a raw row count can show a green quota
 * that the merge endpoint would still reject.
 *
 * `stale` is the half that used to be missing, and it is the half that made
 * this screen lie: an approval the branch has since moved past does not count
 * (plan_branch_merge_service._load_fresh_approver_ids), so a branch with one
 * outdated approval rendered a green "Approvals 1/1" and then failed to merge
 * reporting current=0. Anyone reading the chip concluded the Approve button
 * was broken, because from the outside it was indistinguishable from one.
 *
 * `lost_access` is the same story for people: an approval whose holder was
 * removed from the project or demoted to viewer does not count either
 * (plan_branch_merge_service._check_min_approvals). */
export function computeApprovalQuota(
  detail: PlanBranchDetail | undefined,
  policy: ProjectBranchSettings | undefined,
  branch: PlanBranchSummary,
  user: { id: string } | null,
) {
  const countedApprovals = (detail?.approvals ?? []).filter(
    (a): a is PlanBranchApproval & { user_id: string } =>
      a.user_id !== null && !(policy?.block_self_approval && a.user_id === branch.created_by),
  )
  const approvalsCount = new Set(
    countedApprovals.filter((a) => !a.stale && !a.lost_access).map((a) => a.user_id),
  ).size
  const staleApprovals = new Set(
    countedApprovals.filter((a) => a.stale && !a.lost_access).map((a) => a.user_id),
  ).size
  const lostAccessApprovals = new Set(
    countedApprovals.filter((a) => a.lost_access).map((a) => a.user_id),
  ).size
  const requiredApprovals = policy?.min_approvals ?? 0
  // The author's own Approve is refused by the backend under this policy, so
  // it is not offered as a live button.
  const selfApprovalBlocked =
    policy?.block_self_approval === true && !!user && user.id === branch.created_by
  // Your own approval that the branch has since moved past: "Approve" again
  // refreshes it.
  const myApproval = user ? (detail?.approvals ?? []).find((a) => a.user_id === user.id) : undefined
  const approvedByMe = !!myApproval && !myApproval.stale
  return {
    approvalsCount,
    staleApprovals,
    lostAccessApprovals,
    requiredApprovals,
    selfApprovalBlocked,
    myApproval,
    approvedByMe,
  }
}

/** One primary per state, and it is the next step: Submit on a
 * draft, Approve while in review, Merge once approved. Once your own approval
 * stands, approving is not your next step, so nothing is primary until the
 * quota fills; a stale one still makes "Approve again" the primary. */
export function computePrimaryAction(
  status: PlanBranchStatus,
  approvedByMe: boolean,
): PlanBranchTransitionAction | 'merge' | null {
  return status === 'approved'
    ? 'merge'
    : status === 'ready_for_review'
      ? approvedByMe
        ? null
        : 'approve'
      : status === 'draft' || status === 'changes_requested'
        ? 'submit'
        : null
}

export function getBranchActionLabel(
  action: PlanBranchTransitionAction,
  status: PlanBranchStatus,
  myApproval: PlanBranchApproval | undefined,
): string {
  // "Reopen branch" on an approved branch would read as "open it again"; it
  // moves it back to draft.
  if (action === 'reopen' && status !== 'closed') return 'Move back to draft'
  if (action === 'approve' && myApproval?.stale) return 'Approve again'
  return ACTION_LABEL[action]
}

/** Removals the revert endpoint would refuse as ambiguous renames: the row
 * says so and offers no revert, instead of a dialog offering "Try anyway". */
export function computeRevertBlockedBy(
  entries: PlanDiffEntry[],
  visibleEntries: PlanDiffEntry[],
): Map<string, PlanDiffEntry[]> {
  const blocked = new Map<string, PlanDiffEntry[]>()
  for (const entry of visibleEntries) {
    const outcome = revertOutcome(entries, entry)
    if (outcome.kind === 'ambiguous') blocked.set(entryRowKey(entry), outcome.among)
  }
  return blocked
}

interface UseBranchDetailActionsParams {
  slug: string
  branch: PlanBranchSummary
  diff: PlanBranchDiffSummary | undefined
  diffLoad: DiffLoad
  confirm: Confirm
}

export function useBranchDetailActions({
  slug,
  branch,
  diff,
  diffLoad,
  confirm,
}: UseBranchDetailActionsParams) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { user } = useAuth()
  const usersById = useUsersById()
  const branchCtx = useBranchContext()
  // A branch that is merged, closed or gone can no longer be worked in, so the
  // shell must not keep sending every request to it.
  const leaveEndedBranch = () => {
    if (branchCtx.branchId === branch.id) branchCtx.setBranchId(null)
  }
  // When this session merged the branch — the ticket panel waits for the
  // tracker ticket the merge worker writes a moment later.
  const [mergedAt, setMergedAt] = useState<number | null>(null)
  // The reviewer picker in the review summary. Lifted here so "Submit for
  // review" on a branch with nobody assigned opens it instead of sending the
  // branch to no one.
  const [reviewerPicker, setReviewerPicker] = useState<ReviewerPickerIntent>(null)
  // "As merged": the event the sheet shows lives in the address, so a
  // `?merged=<event id>` link opens it and Back closes it in one step.
  const [searchParams, setSearchParams] = useSearchParams()
  const location = useLocation()
  const mergedTarget = targetFromParams(searchParams)
  const openMergedPreview = useCallback(
    (target: MergePreviewTarget) =>
      setSearchParams((params) => paramsWithTarget(params, target), {
        state: { mergedSheet: true },
      }),
    [setSearchParams],
  )
  // Opened by type and name: once the event's id is known the address names
  // it by id, in place, so Back still closes the sheet in one step.
  const resolveMergedPreview = useCallback(
    (refId: string) =>
      setSearchParams((params) => paramsWithTarget(params, { eventId: refId }), {
        replace: true,
        state: location.state,
      }),
    [setSearchParams, location.state],
  )
  const closeMergedPreview = useCallback(() => {
    // Opened from this page: step back over the entry the click pushed. A
    // pasted link has nothing to step back to, so it is replaced instead.
    if ((location.state as { mergedSheet?: boolean } | null)?.mergedSheet) navigate(-1)
    else setSearchParams((params) => paramsWithTarget(params, null), { replace: true })
  }, [location.state, navigate, setSearchParams])
  // The ticket a branch is named after, linked through the meta field that
  // links event values to the tracker. Main's fields: the
  // template is project-wide and a branch copy carries the same one.
  const metaFieldsQuery = useQuery({
    queryKey: projectMetaFieldsKey(slug),
    queryFn: () => metaFieldsApi.list(slug),
  })
  const ticket = branchTicket(branch.name, metaFieldsQuery.data ?? [])
  const { notifyStepCompleted } = useDemoScenarioActions()

  // Opening the seeded branch's detail completes open-branch, whether the user
  // clicked the list row or followed a deep link. Inert outside the demo's
  // branches chapter — the reducer drops everything but the current step.
  useEffect(() => {
    if (branch.name === SCENARIO_SEEDED.branchName) {
      notifyStepCompleted('branches/open-branch')
    }
  }, [branch.id, branch.name, notifyStepCompleted])

  // Approvals and reviewers live on the detail response; the required quota
  // on the project's merge policy. Together they drive the "Approvals n/N" chip.
  const { data: detail } = useQuery({
    queryKey: planBranchDetailKey(slug, branch.id),
    queryFn: () => planBranchesApi.get(slug, branch.id),
  })
  const { data: policy } = useQuery({
    queryKey: branchSettingsKey(slug),
    queryFn: () => branchSettingsApi.get(slug),
  })
  // The Conflicts panel's own query (same key, so no second request): the
  // "main has moved on" note says whether that actually touches this branch.
  const branchOpen = branch.status !== 'merged' && branch.status !== 'closed'
  const { data: conflicts } = useQuery({
    queryKey: planBranchConflictsKey(slug, branch.id),
    queryFn: () => planBranchesApi.getConflicts(slug, branch.id),
    enabled: branchOpen,
  })
  const unresolvedConflicts = conflicts?.unresolved_count ?? 0

  // One mutation for transitions AND merge: each new action replaces the
  // previous error state, so a stale merge failure can't outlive a later
  // successful transition (or mask its error).
  const actionMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (action: PlanBranchTransitionAction | 'merge') =>
      action === 'merge'
        ? planBranchesApi.merge(slug, branch.id)
        : planBranchesApi.transition(slug, branch.id, action),
    onSuccess: (_data, action) => {
      // An approval counts as review feedback, exactly like a posted comment.
      if (action === 'approve') notifyStepCompleted('branches/comment')
      // Submitting used to change only a chip; say who it went to, or that
      // nobody will know to look yet.
      if (action === 'submit') {
        const names = (detail?.reviewers ?? []).map((r) => displayUser(usersById, r.user_id))
        toast.success(
          names.length > 0
            ? `Sent for review to ${names.join(', ')}`
            : 'Sent for review. Add a reviewer so someone knows to look.',
        )
      }
      if (action === 'merge' || action === 'close') leaveEndedBranch()
      invalidateBranchReview(qc, slug, branch.id)
      // A status change moves no count, and the counted list is a snapshot
      // per open branch: only a merge (main moved, so every "behind" may
      // change) or a reopen (the branch rejoins the counted set) pays for it.
      if (action === 'merge' || action === 'reopen') invalidateBranchCounts(qc, slug)
      if (action === 'merge') {
        setMergedAt(Date.now())
        invalidateMainPlan(qc, slug)
      }
    },
    onError: (error) => {
      // "Resolve the field conflicts below" has to find them below: the panel
      // may be holding an empty answer from before main moved.
      if (isConflictRefusal(error)) {
        void qc.invalidateQueries({ queryKey: planBranchConflictsKey(slug, branch.id) })
      }
    },
  })

  const deleteMut = useMutation({
    // Rendered in the panel below the actions.
    meta: SILENT_ERROR_META,
    mutationFn: () => planBranchesApi.delete(slug, branch.id),
    onSuccess: () => {
      leaveEndedBranch()
      toast.success(`Branch “${branch.name}” deleted`)
      // Leave the deleted id's URL before the list refetches, so the pane
      // does not flash "Branch not found" for a branch the user just removed.
      navigate(projectPath(currentOrgSlug(), slug, '/branches'))
      qc.removeQueries({ queryKey: planBranchDetailKey(slug, branch.id) })
      qc.removeQueries({ queryKey: planBranchDiffKey(slug, branch.id) })
      // A deleted branch waits for nobody's review: Home would keep linking to it.
      void qc.invalidateQueries({ queryKey: myBranchReviewsKey() })
      invalidateBranchCounts(qc, slug)
      return qc.invalidateQueries({ queryKey: planBranchesKey(slug) })
    },
  })

  // Undo one diff entry — the whole entity, or one field of it — back to the
  // state the plan was in when the branch was opened.
  const revertMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: ({ entry, field }: { entry: PlanDiffEntry; field?: string }) =>
      planBranchesApi.revert(slug, branch.id, {
        entity_type: entry.entity_type,
        name: entry.name,
        parent: entry.parent,
        field: field ?? null,
        entity_id: entry.entity_id ?? null,
      }),
    onSuccess: (nextDiff) => {
      // The endpoint answers with the resulting diff; refetching it instead
      // cost a second multi-second request after every revert.
      qc.setQueryData(planBranchDiffKey(slug, branch.id), nextDiff)
      void qc.invalidateQueries({ queryKey: planBranchesKey(slug) })
      void qc.invalidateQueries({ queryKey: planBranchDetailKey(slug, branch.id) })
      void qc.invalidateQueries({ queryKey: planBranchConflictsKey(slug, branch.id) })
      invalidateBranchPlan(qc, slug, branch.id)
      invalidateBranchCounts(qc, slug)
    },
  })

  const view = useMemo(() => diffView(diff), [diff])
  const { visibleEntries, housekeepingEntries, renamedTo, renamedEntityId, removedVariables } =
    view
  const entries = useMemo(() => diff?.entries ?? [], [diff])
  const revertBlockedBy = useMemo(
    () => computeRevertBlockedBy(entries, visibleEntries),
    [entries, visibleEntries],
  )

  const handleRevert = async (entry: PlanDiffEntry, field?: string) => {
    // The dialog describes what the BUTTON does, so it asks `revertOutcome` —
    // the branch-only question the revert endpoint asks — and not `renames`,
    // which is the merge's pairing and consults main. The two genuinely
    // disagree on a branch rename a->b that main independently grew its own b:
    // the merge refuses to pair it, the revert renames the branch's b back to a
    // regardless, and the dialog was reading the merge's "no" as a promise to
    // restore a deletion that the button never performs. The row's
    // chip and label are left reading `renames`, because those describe the
    // merge.
    let prompt: ConfirmPrompt
    if (field) {
      prompt = fieldRevertPrompt(entry, field)
    } else {
      const outcome = revertOutcome(entries, entry)
      // The row offers no revert for this one; see `revertBlockedBy`.
      if (outcome.kind === 'ambiguous') return
      prompt = entryRevertPrompt(entry, outcome)
    }
    const ok = await confirm(prompt)
    if (ok) revertMut.mutate({ entry, field })
  }

  const handleDelete = async () => {
    const ok = await confirm({
      title: 'Delete branch',
      message: `Delete branch "${branch.name}"? Its working copy of the plan, its review and its comments are discarded. This cannot be undone.`,
      confirmLabel: 'Delete',
      variant: 'danger',
    })
    if (ok) deleteMut.mutate()
  }

  const behind = diff?.behind_base === true
  // Through the same paired view `visibleEntries` renders and the list row's
  // ahead badge counts, so the strip cannot contradict the rows under it.
  const counts = pairedDiffCounts(diff)

  // Every merge asks first, with what is about to land.
  const handleMerge = async () => {
    // A diff that failed to load is not an empty one, and one kept from before a
    // failed refresh may miss newer deletions: counting either would hide the
    // properties this merge may delete.
    const prompt =
      diffLoad.status !== 'success'
        ? unknownMergePrompt(unresolvedConflicts)
        : mergePrompt(
            counts,
            removedVariables,
            behind,
            visibleEntries.map((entry) => entry.name),
            unresolvedConflicts,
          )
    const ok = await confirm(prompt)
    if (ok) actionMut.mutate('merge')
  }

  const handleAction = async (action: PlanBranchTransitionAction) => {
    if (action === 'close') {
      const ok = await confirm({
        title: 'Close branch',
        message: `Close "${branch.name}" without merging? Its changes stay on the branch and it can be reopened later.`,
        confirmLabel: 'Close branch',
        variant: 'primary',
      })
      if (!ok) return
    }
    // Nobody assigned yet: ask who should review first, when there is someone
    // other than you to ask. The picker then submits ("Add and submit") or
    // lets the author send it anyway.
    if (
      action === 'submit' &&
      (detail?.reviewers.length ?? 0) === 0 &&
      [...usersById.keys()].some((id) => id !== user?.id)
    ) {
      setReviewerPicker('submit')
      return
    }
    actionMut.mutate(action)
  }

  return {
    user,
    usersById,
    onThisBranch: branchCtx.branchId === branch.id,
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
  }
}
