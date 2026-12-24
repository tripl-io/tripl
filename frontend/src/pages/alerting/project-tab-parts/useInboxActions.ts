import { useCallback, useState, type RefObject } from 'react'
import { useMutation, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { toast } from 'sonner'

import { alertingApi } from '@/api/alerting'
import type { useConfirm } from '@/hooks/useConfirm'
import {
  bulkInboxActionSuccessMessage,
  bulkMuteConfirmMessage,
  falsePositiveConfirmMessage,
  inboxActionSuccessMessage,
  muteConfirmMessage,
} from '@/lib/alertStatus'
import { SILENT_ERROR_META, surfaceError } from '@/lib/errorFeedback'
import {
  alertDeliveriesKey,
  alertInboxGroupItemKey,
  alertInboxGroupKey,
  alertInboxKey,
  type alertInboxListKey,
} from '@/lib/queryKeys'
import type { AlertInboxListResponse } from '@/types'

import type { InboxActionVariables } from '../AlertingInbox'
import { recordInboxActionFailure, type InboxActionFailure } from '../inboxActionErrors'
import type { InboxBulkActionRequest } from '../InboxBulkActionBar'
import type { ListPageParam } from '../listPaging'
import type { NoteDraftStore } from '../noteDraftStore'

import type { InboxActionRequest, InboxBulkActionVariables } from './sections'

export function useInboxActions({
  slug,
  inboxKey,
  noteDraftStore,
  selectedIncidentIdsInView,
  selectedIncidentIdsInViewRef,
  clearIncidentSelection,
  confirm,
}: {
  slug: string
  inboxKey: ReturnType<typeof alertInboxListKey>
  noteDraftStore: NoteDraftStore
  selectedIncidentIdsInView: string[]
  selectedIncidentIdsInViewRef: RefObject<string[]>
  clearIncidentSelection: () => void
  confirm: ReturnType<typeof useConfirm>['confirm']
}) {
  const qc = useQueryClient()

  // Which rows have an action in flight, and which rows' last action failed —
  // per row, not read off the mutation's latest `variables`. With one
  // id, acting on card B while A was in flight re-enabled A's buttons (a second
  // click could go out) and attributed any failure of A to B, so A's error was
  // never rendered on A. The hook-level callbacks below run for EVERY `mutate`,
  // which is what makes this bookkeeping complete.
  const [pendingActionGroupIds, setPendingActionGroupIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const [actionErrors, setActionErrors] = useState<ReadonlyMap<string, InboxActionFailure>>(
    () => new Map(),
  )
  const inboxActionMut = useMutation({
    // The failed card renders the error itself (`actionErrors` below), so the
    // global toast would only say it a second time.
    meta: SILENT_ERROR_META,
    onMutate: ({ group }: InboxActionRequest) => {
      const id = group.correlation_group_id
      setPendingActionGroupIds(current => new Set(current).add(id))
      setActionErrors(current => {
        if (!current.has(id)) return current
        const next = new Map(current)
        next.delete(id)
        return next
      })
    },
    onError: (error, { group }) => {
      // With the card's state at failure time, so the error retires itself once
      // the live card moves on (a colleague resolves it, a bulk action, a
      // refetch) instead of sitting on the card until the page unmounts.
      setActionErrors(current =>
        new Map(current).set(group.correlation_group_id, recordInboxActionFailure(group, error)),
      )
    },
    mutationFn: ({ group, action, mutedUntil, note: draft }: InboxActionRequest) => {
      return alertingApi.applyInboxAction(slug, group.correlation_group_id, {
        action,
        // Two rules, and the split is what makes a note DELETABLE.
        // The server reads an absent note as "leave the stored one alone" and an
        // empty string as "clear it", so:
        //   any other action  → send it only when there is something to say, or
        //                       pressing Acknowledge with an untouched box would
        //                       erase the note already on the incident;
        //   action === 'note' → send it ALWAYS, empty included, because that is
        //                       exactly the request an emptied box is making and
        //                       omitting the key turned it into a silent no-op.
        ...(action === 'note' || draft ? { note: draft } : {}),
        // Keyed on the ACTION, never on the truthiness of `mutedUntil`: `null`
        // is the open-ended mute and has to reach the wire as an explicit
        // `muted_until: null`. A `&& mutedUntil` here dropped the
        // key entirely, so the most far-reaching mute on the page was the one
        // request that said nothing about how long it lasts.
        ...(action === 'mute' ? { muted_until: mutedUntil ?? null } : {}),
      })
    },
    onSuccess: (data, variables) => {
      // The draft has been persisted server-side; drop it so the input goes
      // back to showing the placeholder rather than a stale copy — unless the
      // reader kept typing while the request was out, in which case the box
      // holds words the server has not seen.
      noteDraftStore.clearIfUnchanged(variables.group.correlation_group_id, variables.note)
      // The server returns the group it just wrote, and this used to throw it
      // away and invalidate — so the row the operator touched showed nothing
      // until a refetch landed. Write it into the page that
      // holds it; the refetch below is then a correction, not the only source
      // of feedback.
      const updated = data.group
      qc.setQueryData<InfiniteData<AlertInboxListResponse, ListPageParam>>(inboxKey, current =>
        current && {
          ...current,
          pages: current.pages.map(page => ({
            ...page,
            items: page.items.map(item =>
              item.correlation_group_id === updated.correlation_group_id ? updated : item,
            ),
          })),
        },
      )
      // …and the pinned deep-linked copy, which lives under its own key and
      // would otherwise keep rendering the pre-action status beside the list.
      qc.setQueryData(alertInboxGroupItemKey(slug, updated.correlation_group_id), updated)
      toast.success(
        inboxActionSuccessMessage(variables.action, variables.group.status, data),
      )
    },
    // On settled, not on success: an action can commit and then fail to render
    // its response, and the one thing that must not happen in that case is a
    // list left showing the pre-action state with no refetch coming.
    onSettled: (_data, _error, variables) => {
      const settledId = variables.group.correlation_group_id
      setPendingActionGroupIds(current => {
        if (!current.has(settledId)) return current
        const next = new Set(current)
        next.delete(settledId)
        return next
      })
      // No refetch after a note, which moves no status and so cannot change
      // what this list holds, how it is sorted, or what the filter admits. The
      // group the server returned is already written above, and refetching
      // every loaded page after a comment is pure cost.
      if (variables.action === 'note') {
        // Other filters' cached lists still hold the old note: stale, so they
        // refetch when next shown, and nothing is loaded now.
        void qc.invalidateQueries({ queryKey: alertInboxKey(slug), refetchType: 'none' })
        return
      }
      qc.invalidateQueries({ queryKey: alertInboxKey(slug) })
      qc.invalidateQueries({ queryKey: alertInboxGroupKey(slug) })
      qc.invalidateQueries({ queryKey: alertDeliveriesKey(slug) })
      // No `['scans']` invalidation: an inbox action cannot change a scan
      // config, and a 20-item triage pass refetched that list 20 times for
      // nothing.
    },
  })
  // Stable in TanStack v5, and named so the callback below can depend on it.
  const mutateInboxAction = inboxActionMut.mutate

  /**
   * Every inbox action, with the two that need asking first.
   *
   * The confirms live here because `useConfirm` renders its dialog on this
   * page. "False positive" is the only control on the page that changes
   * detection permanently and it had no confirm at all — only a `title`
   * tooltip, on a button that swapped places with Mute between rows. Mute is
   * confirmed for a different reason: its blast radius is a five-part key and
   * the card can only show so much of it, so the sentence spells the whole key
   * before anything goes quiet.
   */
  const handleInboxAction = useCallback(async (variables: InboxActionVariables) => {
    if (variables.action === 'false_positive') {
      const ok = await confirm({
        title: 'Mark as a false positive',
        message: falsePositiveConfirmMessage(variables.group),
        confirmLabel: 'Mark false positive',
        variant: 'danger',
      })
      if (!ok) return
    }
    // Gated on the action alone. `mutedUntil` is `null` for the open-ended mute,
    // so the previous `&& variables.mutedUntil` skipped the
    // confirmation for the single most far-reaching mute the page can send —
    // the one that never lapses and can only be lifted by hand.
    if (variables.action === 'mute') {
      const ok = await confirm({
        title: 'Mute this incident',
        message: muteConfirmMessage(variables.group, variables.mutedUntil ?? null),
        confirmLabel: 'Mute',
      })
      if (!ok) return
    }
    // An empty note deletes the stored one, and "Clear note" takes the place of
    // "Save note" the moment a save lands, so a second press must not do it.
    if (variables.action === 'note' && !noteDraftStore.get(variables.group.correlation_group_id).trim()) {
      const ok = await confirm({
        title: 'Clear note',
        message: 'Delete the note on this incident? This cannot be undone.',
        confirmLabel: 'Delete note',
        variant: 'danger',
      })
      if (!ok) return
    }
    // The note is read HERE, once, and travels with the request — so the draft
    // the success handler clears is compared against exactly what was sent.
    const note = noteDraftStore.get(variables.group.correlation_group_id).trim()
    mutateInboxAction({ ...variables, note })
  }, [confirm, mutateInboxAction, noteDraftStore])
  const onInboxAction = useCallback(
    (variables: InboxActionVariables) => { void handleInboxAction(variables) },
    [handleInboxAction],
  )

  /**
   * One triage decision, applied to every selected incident in ONE request.
   *
   * A SEPARATE mutation from `inboxActionMut`, not a widened one, and that is
   * deliberate: the single-incident mutation's response contract, its optimistic
   * cache write and its toast wording were each fixed in response to a specific
   * reported defect, and the row-level
   * `pendingGroupIds` / `actionErrors` it feeds have no meaning for a batch that
   * has no single row. Sharing one mutation would have meant teaching all of
   * that to tell the two apart.
   *
   * The batch is ALL-OR-NOTHING server-side: every id is validated in one query
   * before anything is written, and an unknown id rejects the whole request with
   * a 404 having mutated nothing. So there is no partial-success state to model
   * here, no per-item error list, and nothing to reconcile — the selection
   * either all moved or none of it did.
   */
  const inboxBulkActionMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: ({ correlationGroupIds, action, mutedUntil, note }: InboxBulkActionVariables) =>
      alertingApi.applyInboxBulkAction(slug, {
        correlation_group_ids: correlationGroupIds,
        action,
        // Present or absent, never empty — the bar drops an untouched box before
        // it ever reaches here (see `InboxBulkActionRequest.note`). The single
        // route's `action === 'note'` branch has no counterpart because clearing
        // in bulk is not offered: an empty string would wipe whatever each of N
        // incidents separately had to say, from a box showing none of it.
        ...(note ? { note } : {}),
        // Keyed on the ACTION, never on the truthiness of `mutedUntil` — the
        // exact rule the single route follows, and for the exact same reason:
        // `null` IS the open-ended mute and has to arrive as an explicit
        // `muted_until: null`, which an `&& mutedUntil` spread would drop.
        // A bulk indefinite mute is the furthest-reaching request
        // this page can send, so it is the last one that should be ambiguous
        // about how long it lasts.
        ...(action === 'mute' ? { muted_until: mutedUntil ?? null } : {}),
      }),
    onSuccess: (data, variables) => {
      // Redraw every card the batch rebuilt, from the response, exactly as the
      // single route does for its one card — the difference is
      // only that the lookup is a Map instead of an equality test. Without this
      // an operator who just acknowledged twelve incidents watches twelve rows
      // sit unchanged until a refetch lands.
      //
      // Indexed by `correlation_group_id` and NOT zipped by position: the
      // response may legitimately be shorter than the request when an
      // incident's deliveries were deleted concurrently, and a positional join
      // would then write the wrong card into the wrong row.
      const rebuiltById = new Map(
        data.groups.map(group => [group.correlation_group_id, group]),
      )
      qc.setQueryData<InfiniteData<AlertInboxListResponse, ListPageParam>>(inboxKey, current =>
        current && {
          ...current,
          pages: current.pages.map(page => ({
            ...page,
            items: page.items.map(
              item => rebuiltById.get(item.correlation_group_id) ?? item,
            ),
          })),
        },
      )
      // …and the pinned deep-linked copy under its own key, which can be one of
      // the selected incidents and would otherwise keep rendering the
      // pre-action status beside a list that has moved on.
      for (const group of data.groups) {
        qc.setQueryData(alertInboxGroupItemKey(slug, group.correlation_group_id), group)
      }
      // The decision has been spent, so the selection that expressed it is
      // gone. Leaving it ticked invites the same batch being applied twice, and
      // re-reading a bar that says "12 selected" after acting on twelve is the
      // page asking a question it has already answered.
      clearIncidentSelection()
      toast.success(
        bulkInboxActionSuccessMessage(
          variables.action,
          // What was ASKED FOR, not `data.groups.length`. A group missing from
          // the response was still mutated and still audited — it merely has no
          // deliveries left to render a card from — so counting the response
          // would under-report a decision that fully landed.
          variables.correlationGroupIds.length,
          variables.mutedUntil ?? null,
        ),
      )
    },
    // A toast, because there is no row to put this in. The single route renders
    // its failure inside the card it belongs to; a batch spans
    // N cards and belongs to none of them, and the one thing worse than a toast
    // here would be the same message stamped onto twelve rows.
    onError: error => {
      surfaceError(error)
    },
    // On settled, not on success — same reasoning as the single route: an action
    // can commit and then fail to render its response, and a list left showing
    // the pre-action state with no refetch coming is the worst of the outcomes.
    onSettled: (_data, _error, variables) => {
      // …carrying the single route's `note` exemption, which this branch used to
      // say it did not need because "the bar offers only actions that move
      // status". That stopped being true the moment the bar grew a note,
      // and it is the exemption that matters MOST here: a
      // note-only batch moves no status on any of up to 200 incidents, so
      // invalidating would refetch every loaded page of an accumulating list to
      // arrive at the cards `onSuccess` has already written.
      if (variables.action === 'note') {
        void qc.invalidateQueries({ queryKey: alertInboxKey(slug), refetchType: 'none' })
        return
      }
      qc.invalidateQueries({ queryKey: alertInboxKey(slug) })
      qc.invalidateQueries({ queryKey: alertInboxGroupKey(slug) })
      qc.invalidateQueries({ queryKey: alertDeliveriesKey(slug) })
    },
  })

  /**
   * Every bulk action, with the one that needs asking first.
   *
   * The ids are read ONCE, here, and travel with the request. The confirmation
   * below is awaited, so the selection could change while the dialog is open —
   * and the sentence the operator agreed to names a count. Acting on anything
   * other than what that sentence described would make the confirmation a lie.
   *
   * `false_positive` is absent by TYPE rather than by an early return: the bar
   * cannot raise it (see `AlertInboxBulkAction`), so there is no branch here to
   * forget to write. The server refuses it independently with a 422.
   */
  const handleInboxBulkAction = async ({ action, mutedUntil, note }: InboxBulkActionRequest) => {
    const chosen = selectedIncidentIdsInView
    if (chosen.length === 0) return
    // Re-read after any await, then INTERSECT with what was chosen: the ref
    // holds what is selected and visible right now, and the intersection means
    // the request can only ever shrink relative to what the operator ticked. It
    // can never grow into a row they did not choose, and it can never include a
    // row the page pruned while the dialog was open.
    const stillSelected = () => {
      const live = new Set(selectedIncidentIdsInViewRef.current)
      return chosen.filter(id => live.has(id))
    }
    let correlationGroupIds = chosen
    if (action === 'mute') {
      // Mute is confirmed here for the same reason it is on a single incident —
      // it is the only action that survives the scope going quiet — plus the
      // reason that only exists in bulk: the single-incident sentence names the
      // blast radius of ONE incident, and the number of incidents about to go
      // silent is the fact a bulk mute adds and the one an operator cannot
      // recover from not knowing.
      const ok = await confirm({
        title: 'Mute these incidents',
        message: bulkMuteConfirmMessage(chosen.length, mutedUntil ?? null),
        confirmLabel: 'Mute',
      })
      if (!ok) return
      correlationGroupIds = stillSelected()
      // Everything they ticked went away while they read the sentence. Silently
      // posting nothing would read as a mute that worked.
      if (correlationGroupIds.length === 0) {
        toast.error('Those incidents are no longer in view — nothing was muted.')
        return
      }
    }
    inboxBulkActionMut.mutate({ correlationGroupIds, action, mutedUntil, note })
  }

  return {
    pendingActionGroupIds,
    actionErrors,
    onInboxAction,
    handleInboxBulkAction,
    isBulkPending: inboxBulkActionMut.isPending,
  }
}
