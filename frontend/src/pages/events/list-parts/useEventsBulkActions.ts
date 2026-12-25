import { createElement, useCallback, useState } from 'react'
import { toast } from 'sonner'
import { ConfirmImpactMessage } from '@/components/dependencies/ImpactNotice'
import type { ConfirmOptions } from '@/hooks/useConfirm'
import { useRequestScope } from '@/hooks/useRequestScope'
import { EVENT_STATUS_LABELS, type EventStatus } from '@/lib/eventStatus'
import { getErrorMessage } from '@/lib/utils'
import type { EventListItem } from '@/types'
import { bulkUpdateConfirmation } from '../bulkConfirm'
import {
  buildBulkUndo,
  bulkPreviousValues,
  type BulkUpdatePatch,
  type EventMutations,
} from '../useEventMutations'
import { useEventsBulkDelete } from '../useEventsBulkDelete'
import { bulkUpdateSummary } from './eventsListHelpers'

export function useEventsBulkActions({
  slug,
  branchId,
  sweepKey,
  usersById,
  rawEvents,
  selectedEventIds,
  selectedVisibleEventIds,
  mutations,
  confirm,
  applyColumnFilters,
  fetchAllMatching,
  selectAll,
  clearSelection,
}: {
  slug: string | undefined
  branchId: string | null
  sweepKey: string
  usersById: ReadonlyMap<string, { name?: string | null; email: string }>
  rawEvents: EventListItem[]
  selectedEventIds: string[]
  selectedVisibleEventIds: string[]
  mutations: EventMutations
  confirm: (opts: ConfirmOptions) => Promise<boolean>
  applyColumnFilters: (rows: EventListItem[]) => EventListItem[]
  fetchAllMatching: () => Promise<EventListItem[]>
  selectAll: (ids: string[]) => void
  clearSelection: () => void
}) {
  const { bulkDeleteMut, bulkUpdateMut, bulkUndoMut } = mutations
  const { begin: beginSelectAll, cancel: cancelSelectAll } = useRequestScope(sweepKey)
  // The view whose sweep locks the bulk bar. An abandoned sweep lets go at
  // once: its answer will be dropped, so there is nothing to wait for.
  const [lockingSweep, setLockingSweep] = useState<string | null>(null)
  if (lockingSweep !== null && lockingSweep !== sweepKey) setLockingSweep(null)
  const handleClearSelection = useCallback(() => {
    cancelSelectAll()
    setLockingSweep(null)
    clearSelection()
  }, [cancelSelectAll, clearSelection])

  const handleBulkDelete = useEventsBulkDelete({
    slug,
    branchId,
    selectedEventIds,
    selectedVisibleEventIds,
    bulkDeleteMut,
    confirm,
  })

  const ownerName = useCallback(
    (id: string) => {
      const user = usersById.get(id)
      return user ? user.name ?? user.email : 'the chosen owner'
    },
    [usersById],
  )

  // Bulk actions operate on the FULL selection (`selectedEventIds`), not just
  // the loaded rows, so "select all N matching" can sweep events that have not
  // scrolled into view yet. Each one asks first when the sweep reaches rows off
  // screen, is large, or archives, and says what it did when it lands,
  // with an Undo where every row's previous value is known.
  const runBulkUpdate = useCallback(async (patch: BulkUpdatePatch, actionLabel: string) => {
    const eventIds = selectedEventIds
    if (!eventIds.length) return
    // What each row holds in the list the table renders, taken before anything
    // changes, for the Undo.
    const undo = buildBulkUndo(eventIds, patch, bulkPreviousValues(rawEvents, eventIds))
    const confirmation = bulkUpdateConfirmation({
      selectedCount: eventIds.length,
      selectedVisibleCount: selectedVisibleEventIds.length,
      actionLabel,
      archives: patch.status === 'archived',
      deprecates: patch.status === 'deprecated',
    })
    // Retiring events lists what depends on them under the question (#257):
    // a warning, the Apply stays armed. Archive is sent as a deprecation — the
    // events stay in the plan, out of the active set.
    const retires = patch.status === 'archived' || patch.status === 'deprecated'
    if (confirmation && !(await confirm(
      retires && slug
        ? {
            ...confirmation,
            message: createElement(ConfirmImpactMessage, {
              message: confirmation.message,
              slug,
              branchId,
              changes: eventIds.map(id => ({ kind: 'event' as const, id, change: 'deprecate' as const })),
            }),
          }
        : confirmation,
    ))) return
    bulkUpdateMut.mutate({ eventIds, ...patch }, {
      onSuccess: () => {
        toast.success(bulkUpdateSummary(eventIds.length, patch, ownerName), {
          // One mutation for every group: it leaves the selection the operator
          // has made since alone and refreshes the lists once. A failure
          // raises the global error toast.
          action: undo ? { label: 'Undo', onClick: () => bulkUndoMut.mutate(undo) } : undefined,
        })
      },
    })
  }, [
    branchId,
    bulkUndoMut,
    bulkUpdateMut,
    confirm,
    ownerName,
    rawEvents,
    selectedEventIds,
    selectedVisibleEventIds,
    slug,
  ])

  const handleBulkSetStatus = useCallback((status: EventStatus) => {
    void runBulkUpdate({ status }, `Set status to ${EVENT_STATUS_LABELS[status]}`)
  }, [runBulkUpdate])

  const handleBulkMarkReviewed = useCallback(() => {
    void runBulkUpdate({ reviewed: true }, 'Mark as verified')
  }, [runBulkUpdate])

  // `null` is a value here, not an absence: the bulk patch keys off which fields
  // were SENT, so `owner_id: null` clears the owner across the selection and an
  // omitted `owner_id` leaves it alone.
  const handleBulkAssignOwner = useCallback((userId: string | null) => {
    void runBulkUpdate(
      { owner_id: userId },
      userId === null ? 'Unassign owner' : `Assign to ${ownerName(userId)}`,
    )
  }, [ownerName, runBulkUpdate])

  // Pull every id matching the current view and select them, so triage can
  // accept or archive an entire prefix/queue in one bulk action. The column
  // filters apply here too: selecting the server's 5,000 under a column filter
  // showing 12 rows, then deleting, deleted 5,000 events.
  const handleSelectAllMatching = useCallback(async () => {
    const ticket = beginSelectAll()
    setLockingSweep(sweepKey)
    try {
      const ids = applyColumnFilters(await fetchAllMatching()).map(event => event.id)
      if (ticket.isCurrent() && ids.length) selectAll(ids)
    } catch (error) {
      // The sweep is a bare awaited request — no query cache, no mutation, so
      // nothing else reports it and the button would just stop spinning with
      // the selection unchanged.
      if (!ticket.isCurrent()) return
      toast.error(`Could not select all matching events — ${getErrorMessage(error)}`)
    } finally {
      // An abandoned sweep must not unlock a newer one.
      if (ticket.isCurrent()) setLockingSweep(null)
    }
  }, [applyColumnFilters, beginSelectAll, fetchAllMatching, selectAll, sweepKey])

  return {
    lockingSweep,
    handleClearSelection,
    handleBulkDelete,
    handleBulkSetStatus,
    handleBulkMarkReviewed,
    handleBulkAssignOwner,
    handleSelectAllMatching,
  }
}
