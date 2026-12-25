import { useId } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  GitCompare,
  GitMerge,
  Info,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react'

import { Chip, type ChipTone } from '@/components/primitives/chip'
import { Panel } from '@/components/settings/kit'
import { DisabledReason, disabledReasonAria } from '@/components/states'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/ui/icon-button'
import { WatchButton } from '@/components/watch-button'
import { useBranchLinkProps } from '@/hooks/useBranch'
import type { UsersById } from '@/hooks/useUsersById'
import type { BranchTicket } from '@/lib/branchTicket'
import { formatRelativeTime } from '@/lib/datetime'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf, pluralize } from '@/lib/plural'
import type {
  PlanBranchConflicts,
  PlanBranchDetail,
  PlanBranchStatus,
  PlanBranchSummary,
  PlanBranchTransitionAction,
  ProjectBranchSettings,
} from '@/types'
import {
  type BehindNote,
  type DiffLoad,
  INCOMPLETE_BASE_MESSAGE,
} from '../branchDiffModel'
import {
  ALLOWED_TRANSITIONS,
  DIFF_VERDICTS,
  RENAMED_META,
  STATUS_LABEL,
  STATUS_TONE,
  branchAuthor,
  nextStepText,
} from '../branchMeta'
import { BranchReviewSummary, type ReviewerPickerIntent } from '../BranchReviewers'
import { ShipsInField } from '../ShipsInField'
import { DiffLoadNotice } from './BranchChangesPanel'

interface BranchSummaryPanelProps {
  slug: string
  branch: PlanBranchSummary
  detail: PlanBranchDetail | undefined
  policy: ProjectBranchSettings | undefined
  conflicts: PlanBranchConflicts | undefined
  usersById: UsersById
  ticket: BranchTicket | null
  canWrite: boolean
  onThisBranch: boolean
  landed: boolean
  diffLoad: DiffLoad
  diffLoading: boolean
  counts: { added: number; removed: number; changed: number; renamed: number; total: number }
  approvalsCount: number
  staleApprovals: number
  lostAccessApprovals: number
  requiredApprovals: number
  emptyBranch: boolean
  note: BehindNote
  neutralNote: boolean
  canUpdateFromMain: boolean
  mergeNeedsUpdate: boolean
  reasons: Partial<Record<PlanBranchTransitionAction, string>>
  primaryAction: PlanBranchTransitionAction | 'merge' | null
  actionLabel: (action: PlanBranchTransitionAction) => string
  reviewerPicker: ReviewerPickerIntent
  onReviewerPickerChange: (intent: ReviewerPickerIntent) => void
  isActionPending: boolean
  isDeletePending: boolean
  actionError: string | null
  deleteErrorMessage: string | null
  actionSuccess: string | null
  onDelete: () => void
  onOpenUpdate: () => void
  onMerge: () => void
  onAction: (action: PlanBranchTransitionAction) => void
  onSubmitForReview: () => void
}

export function BranchSummaryPanel({
  slug,
  branch,
  detail,
  policy,
  conflicts,
  usersById,
  ticket,
  canWrite,
  onThisBranch,
  landed,
  diffLoad,
  diffLoading,
  counts,
  approvalsCount,
  staleApprovals,
  lostAccessApprovals,
  requiredApprovals,
  emptyBranch,
  note,
  neutralNote,
  canUpdateFromMain,
  mergeNeedsUpdate,
  reasons,
  primaryAction,
  actionLabel,
  reviewerPicker,
  onReviewerPickerChange,
  isActionPending,
  isDeletePending,
  actionError,
  deleteErrorMessage,
  actionSuccess,
  onDelete,
  onOpenUpdate,
  onMerge,
  onAction,
  onSubmitForReview,
}: BranchSummaryPanelProps) {
  const branchLink = useBranchLinkProps()
  const reasonIdBase = useId()
  const transitions = ALLOWED_TRANSITIONS[branch.status]
  const reviewerCount = detail?.reviewers.length ?? 0

  return (
    <Panel
      // The branch is what this page is about, so its name reads as the
      // page's heading in mono, not as a 12.5px card title.
      title={<span className="mono text-heading">{branch.name}</span>}
      subtitle={`Opened by ${branchAuthor(branch, usersById)} · updated ${formatRelativeTime(branch.updated_at)}`}
      right={
        <>
          {ticket ? (
            <a
              href={ticket.href}
              target="_blank"
              rel="noreferrer"
              className="mono inline-flex items-center gap-0.5 text-caption hover:underline text-accent"
              title={`Open ${ticket.key} in ${ticket.field.display_name}`}
            >
              {ticket.key}
              <ArrowUpRight className="size-3" aria-hidden />
            </a>
          ) : null}
          {requiredApprovals > 0 && branch.status !== 'merged' ? (
            <Chip
              tone={
                approvalsCount >= requiredApprovals
                  ? 'success'
                  : staleApprovals > 0 || lostAccessApprovals > 0
                    ? 'warning'
                    : 'neutral'
              }
              size="xs"
              title={
                [
                  staleApprovals > 0
                    ? `${countOf(staleApprovals, 'approval no longer matches', 'approvals no longer match')} this branch's contents and ${pluralize(staleApprovals, 'does', 'do')} not count. Approve again to refresh the review.`
                    : null,
                  lostAccessApprovals > 0
                    ? `${countOf(lostAccessApprovals, 'approval comes', 'approvals come')} from someone who can no longer edit this project and ${pluralize(lostAccessApprovals, 'does', 'do')} not count.`
                    : null,
                ]
                  .filter(Boolean)
                  .join(' ') ||
                `${countOf(requiredApprovals, 'approval', 'approvals')} required by the merge policy`
              }
            >
              Approvals {approvalsCount}/{requiredApprovals}
              {staleApprovals > 0 ? ` · ${staleApprovals} stale` : ''}
              {lostAccessApprovals > 0 ? ` · ${lostAccessApprovals} without access` : ''}
            </Chip>
          ) : null}
          {/* The lifecycle strip below already names Draft, In review,
              Approved and Merged; the chip stays for the two states it
              cannot show. */}
          {(branch.status === 'changes_requested' || branch.status === 'closed') && (
            <Chip tone={STATUS_TONE[branch.status]} size="xs">
              {STATUS_LABEL[branch.status]}
            </Chip>
          )}
          {/* Review requests, approvals, the merge and comments (#259). */}
          <WatchButton slug={slug} entityType="branch" entityId={branch.id} size="sm" />
        </>
      }
    >
      {/* The header keeps identity only (name, approvals, status); the
          lifecycle and the next step lead the body, so "how do I get this
          live" has an answer on the page. */}
      <ReviewProgress
        status={branch.status}
        next={nextStepText({
          status: branch.status,
          required: requiredApprovals,
          approvals: approvalsCount,
          blockSelf: policy?.block_self_approval === true,
          reviewers: reviewerCount,
          empty: emptyBranch,
        })}
      />
      <ShipsInField slug={slug} branch={branch} />
      {/* Authoring on the branch you are reviewing, as one explicit action
          that says it switches you onto the branch; the sidebar
          switcher is a different surface. Hidden once the branch is merged or
          closed, for the same reason its rows lose their Edit action. On a
          phone the actions get their own full-width row instead of wrapping
          around the header chips. */}
      {!landed || (canWrite && branch.status !== 'merged') ? (
        <div
          className="flex flex-wrap items-center gap-2 border-t px-4 py-2.5 border-border-subtle"
        >
          {!landed ? (
            <>
              {onThisBranch ? (
                <Chip tone="info" icon={<Check className="size-3" aria-hidden="true" />}>
                  You’re on this branch
                </Chip>
              ) : null}
              <Button asChild variant="outline" size="sm" className="max-sm:flex-1">
                <Link {...branchLink(projectPath(currentOrgSlug(), slug, '/events'), branch.id)}>
                  <GitCompare className="size-3.5" aria-hidden="true" />
                  {onThisBranch ? 'Go to events' : canWrite ? 'Work on this branch' : 'View events on this branch'}
                </Link>
              </Button>
              {canWrite && (
                // Filled: it is what a branch is opened for, and as a ghost
                // beside "Go to events" analysts could not find it.
                <Button asChild size="sm" className="max-sm:flex-1">
                  <Link
                    {...branchLink(projectPath(currentOrgSlug(), slug, '/events/all/new'), branch.id)}
                    aria-label="New event on this branch"
                  >
                    <Plus className="size-3.5" aria-hidden="true" />
                    New event on branch
                  </Link>
                </Button>
              )}
            </>
          ) : null}
          {/* Not on a merged branch: deleting it throws away the review
              history, the comments and the ticket link of work that is on
              main now. */}
          {canWrite && branch.status !== 'merged' && (
            <IconButton
              variant="ghost"
              className="ml-auto text-fg-tertiary hover:text-[var(--danger)]"
              onClick={onDelete}
              disabled={isDeletePending}
              label="Delete branch"
            >
              <Trash2 className="size-3.5" aria-hidden="true" />
            </IconButton>
          )}
        </div>
      ) : null}
      <div
        className="flex flex-wrap items-center gap-x-[18px] gap-y-2 border-t px-4 py-3 border-border-subtle"
      >
        {diffLoad.status !== 'success' ? (
          // Never the zero counts: "+0 ~0 −0" over an unloaded diff reads as
          // an empty branch, which is the false state measured on
          // production. The strip carries the live region;
          // the Changes card below shows the same wait for the eye only.
          <DiffLoadNotice load={diffLoad} live />
        ) : (
          <>
            {/* Non-zero kinds first; a zero stays in its place but quiet, so
                "+0" and "−0" no longer pull the eye like the real change.
                */}
            {(
              [
                { tone: 'warning', sym: '~', n: counts.changed, label: 'modified' },
                { tone: 'success', sym: '+', n: counts.added, label: 'added' },
                { tone: 'danger', sym: '−', n: counts.removed, label: 'removed' },
              ] as const
            )
              .slice()
              .sort((a, b) => Number(b.n > 0) - Number(a.n > 0))
              .map((c) => (
                <SummaryCount key={c.label} tone={c.tone} sym={c.sym} n={c.n} label={c.label} />
              ))}
            {/* Shown only when there is one, and shown rather than left implicit:
                a rename subtracts itself from "added" and from "removed", and a
                reviewer watching two counts drop with no new label beside them is
                owed the word that explains where the rows went. */}
            {counts.renamed > 0 ? (
              <SummaryCount
                tone={RENAMED_META.tone}
                sym={RENAMED_META.sym}
                n={counts.renamed}
                label="renamed"
              />
            ) : null}
          </>
        )}
      </div>
      {/* `behind_base` is a yes/no, not a distance: it used to print "↓ 1
          behind main" as if main were one change ahead. Amber only
          when main's newer changes overlap this branch's or the merge would
          refuse; otherwise neutral — and in every case with the action that
          brings main in, rather than advice to recreate the branch. */}
      {(diffLoad.status === 'success' || conflicts?.behind !== undefined) && note.kind !== 'none' ? (
        <div
          role="note"
          className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t px-4 py-2.5 text-caption"
          style={{
            borderColor: 'var(--border-subtle)',
            color: neutralNote ? 'var(--fg-subtle)' : 'var(--warning)',
          }}
        >
          <span className="flex min-w-0 flex-1 items-start gap-1.5">
            {neutralNote ? (
              <Info className="mt-[2px] size-3 shrink-0" aria-hidden="true" />
            ) : (
              <AlertTriangle className="mt-[2px] size-3 shrink-0" aria-hidden="true" />
            )}
            {note.kind === 'overlap' ? (
              <a href="#branch-conflicts" className="underline underline-offset-2">
                {countOf(note.count, 'entity you changed was', 'entities you changed were')}{' '}
                also changed on main — resolve below.
              </a>
            ) : note.kind === 'blocked' ? (
              <span>
                Main changed entities this branch also changes. Update from main to bring them in
                before merging.
              </span>
            ) : note.kind === 'legacy' ? (
              <span>{INCOMPLETE_BASE_MESSAGE}</span>
            ) : note.kind === 'moved' ? (
              <span>Main has newer changes since this branch was created.</span>
            ) : (
              <span>Main has newer changes to other entities — safe to merge.</span>
            )}
          </span>
          {canUpdateFromMain ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="max-sm:w-full"
              onClick={onOpenUpdate}
            >
              <RefreshCw className="size-3.5" aria-hidden="true" />
              Update from main
            </Button>
          ) : null}
        </div>
      ) : null}
      <BranchReviewSummary
        slug={slug}
        branch={branch}
        detail={detail}
        usersById={usersById}
        canWrite={canWrite}
        picker={reviewerPicker}
        onPickerChange={onReviewerPickerChange}
        onSubmitForReview={onSubmitForReview}
      />
      {/* Every status change, Merge included, in one row with exactly one
          primary: the next step. The reason a button is disabled is
          written under the row, where a `title` on a disabled button was
          never shown (#237). */}
      {canWrite && (transitions.length > 0 || branch.status === 'approved') && (
        <div
          className="flex flex-col gap-2 border-t px-4 py-3 border-border-subtle"
        >
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:flex-wrap">
            {branch.status === 'approved' ? (
              mergeNeedsUpdate ? (
                <Button
                  size="sm"
                  className="max-sm:h-10 max-sm:w-full"
                  disabled={isActionPending}
                  onClick={onOpenUpdate}
                >
                  <RefreshCw className="size-3.5" aria-hidden="true" />
                  Update from main first
                </Button>
              ) : (
                <Button
                  size="sm"
                  className="max-sm:h-10 max-sm:w-full"
                  disabled={isActionPending || diffLoading}
                  onClick={onMerge}
                >
                  <GitMerge className="size-3.5" aria-hidden="true" />
                  Merge to main
                </Button>
              )
            ) : null}
            {transitions
              .slice()
              .sort((a, b) => Number(b === primaryAction) - Number(a === primaryAction))
              .map((action) => {
                const reason = reasons[action] ?? null
                const id = `${reasonIdBase}-${action}`
                return (
                  <Button
                    key={action}
                    size="sm"
                    className="max-sm:h-10 max-sm:w-full"
                    variant={action === primaryAction && !reason ? 'default' : 'outline'}
                    disabled={
                      isActionPending ||
                      !!reason ||
                      (diffLoading && DIFF_VERDICTS.has(action))
                    }
                    {...disabledReasonAria(id, reason)}
                    onClick={() => void onAction(action)}
                  >
                    {actionLabel(action)}
                  </Button>
                )
              })}
          </div>
          {transitions.map((action) => (
            <DisabledReason
              key={action}
              id={`${reasonIdBase}-${action}`}
              reason={reasons[action] ?? null}
              tone="muted"
            />
          ))}
        </div>
      )}
      {actionError ? (
        <p
          role="alert"
          className="border-t px-4 py-2.5 text-caption border-border-subtle text-danger"
        >
          {actionError}
        </p>
      ) : null}
      {deleteErrorMessage !== null ? (
        <p
          role="alert"
          className="border-t px-4 py-2.5 text-caption border-border-subtle text-danger"
        >
          Could not delete the branch: {deleteErrorMessage}
        </p>
      ) : null}
      {actionSuccess ? (
        <p
          className="border-t px-4 py-2.5 text-caption border-border-subtle text-success"
        >
          {actionSuccess}
        </p>
      ) : null}
    </Panel>
  )
}

function SummaryCount({
  tone,
  sym,
  n,
  label,
}: {
  tone: ChipTone
  sym: string
  n: number
  label: string
}) {
  const quiet = n === 0
  return (
    <div className="flex items-baseline gap-1.5">
      <span
        className={quiet ? 'tnum text-body' : 'tnum text-body font-semibold'}
        style={{ color: quiet ? 'var(--fg-faint)' : `var(--${tone})` }}
      >
        {sym}
        {n}
      </span>
      <span className="text-caption" style={{ color: quiet ? 'var(--fg-faint)' : 'var(--fg-subtle)' }}>
        {label}
      </span>
    </div>
  )
}

const PROGRESS_STEPS: { label: string; reached: readonly PlanBranchStatus[] }[] = [
  { label: 'Draft', reached: ['draft', 'changes_requested', 'ready_for_review', 'approved', 'merged'] },
  { label: 'In review', reached: ['ready_for_review', 'approved', 'merged'] },
  { label: 'Approved', reached: ['approved', 'merged'] },
  { label: 'Merged', reached: ['merged'] },
]

const CURRENT_STEP: Partial<Record<PlanBranchStatus, string>> = {
  draft: 'Draft',
  changes_requested: 'Draft',
  ready_for_review: 'In review',
  approved: 'Approved',
}

/** Draft · In review · Approved · Merged, with the current step emphasised,
 * and the next-step sentence. A landed branch shows only the sentence: its
 * status chip already says where it ended. */
function ReviewProgress({ status, next }: { status: PlanBranchStatus; next: string }) {
  const current = CURRENT_STEP[status]
  return (
    <div className="flex flex-col gap-1.5 px-4 py-3">
      {current ? (
        <ol aria-label="Review progress" className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-caption">
          {PROGRESS_STEPS.map((step, index) => {
            const isCurrent = step.label === current
            const reached = step.reached.includes(status)
            return (
              <li
                key={step.label}
                aria-current={isCurrent ? 'step' : undefined}
                className="flex items-center gap-1.5"
                style={{
                  color: isCurrent ? 'var(--fg)' : reached ? 'var(--fg-secondary)' : 'var(--fg-faint)',
                  fontWeight: isCurrent ? 600 : undefined,
                }}
              >
                {index > 0 ? (
                  <span aria-hidden="true" className="text-fg-tertiary">
                    ·
                  </span>
                ) : null}
                {step.label}
              </li>
            )
          })}
        </ol>
      ) : null}
      <p className="text-body-sm text-fg-secondary">
        {next}
      </p>
    </div>
  )
}
