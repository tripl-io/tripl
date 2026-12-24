import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { reconciliationApi } from '@/api/reconciliation'
import type { ConfirmOptions } from '@/hooks/useConfirm'
import { splitDeadEvents } from '@/lib/coverage'
import { eventNameLabel } from '@/lib/eventName'
import { countOf } from '@/lib/plural'
import { deadEventsKey } from '@/lib/queryKeys'
import { DEAD_DAYS, PAGE_SIZE } from './reconciliationHelpers'

export function useDeadEventsState({
  slug,
  search,
  groupByType,
  askInTurn,
  invalidatePlan,
}: {
  slug: string | undefined
  search: string
  groupByType: boolean
  askInTurn: (options: ConfirmOptions) => Promise<boolean>
  invalidatePlan: () => void
}) {
  // A Set, not an array: select-all used `includes` over arrays, O(n²) on a
  // large plan.
  const [selectedDead, setSelectedDead] = useState<ReadonlySet<string>>(() => new Set())
  const [deadShown, setDeadShown] = useState(PAGE_SIZE)
  const [deadError, setDeadError] = useState<string | null>(null)
  const [archiveNotice, setArchiveNotice] = useState<string | null>(null)

  const deadQuery = useQuery({
    queryKey: deadEventsKey(slug, DEAD_DAYS),
    queryFn: () => reconciliationApi.deadEvents(slug!, DEAD_DAYS),
    enabled: !!slug,
  })

  // Dead-events list is resolved on the default branch (the deadEvents query
  // sends no `?branch`), so archive must target the same branch to keep the
  // selected ids valid — otherwise the atomic endpoint 404s. It is therefore
  // only offered on main (`canArchive`); revisit if dead-events ever becomes
  // branch-aware.
  const archiveMutation = useMutation({
    mutationFn: (eventIds: string[]) => reconciliationApi.archiveDeadEvents(slug!, eventIds),
    onSuccess: (result) => {
      setSelectedDead(new Set())
      setDeadError(null)
      setArchiveNotice(`${countOf(result.archived_count, 'event', 'events')} archived.`)
      invalidatePlan()
    },
    onError: (err: unknown) => {
      setDeadError(err instanceof Error ? err.message : 'Archive failed')
    },
  })

  const needle = search.trim().toLowerCase()
  // The Missing list matches the label shown ('(unnamed event)' for a blank
  // name); the inbox matches the raw name on the server, so a blank name is
  // found only by the Missing list. Accepted: a blank name has nothing to search.
  const matchesSearch = (name: string) => !needle || eventNameLabel(name).toLowerCase().includes(needle)

  const dead = deadQuery.data
  const allDeadItems = dead?.items ?? []
  // Listed here, but left out of the Home and Coverage counts.
  const deadPlaceholders = dead ? splitDeadEvents(dead).hiddenPlaceholders : 0
  // One type on every row ("Old") tells rows nothing apart; show it when it does.
  const deadTypesDiffer = new Set(allDeadItems.map((item) => item.event_type_name ?? '')).size > 1
  const grouped = groupByType && deadTypesDiffer
  const deadItems = allDeadItems
    .filter((item) => matchesSearch(item.name))
    // Stable: names keep the server's order inside each type.
    .sort((a, b) => (grouped ? (a.event_type_name ?? '').localeCompare(b.event_type_name ?? '') : 0))
  const shownDeadItems = deadItems.slice(0, deadShown)
  const shownDeadIds = shownDeadItems.map((item) => item.event_id)
  // Read the selection through the current list: an id that dropped out of a
  // refetch used to stay selected, and the atomic archive endpoint then 404ed
  // the whole batch.
  const selectedDeadIds = deadItems
    .map((item) => item.event_id)
    .filter((id) => selectedDead.has(id))
  const allDeadSelected =
    shownDeadIds.length > 0 && shownDeadIds.every((id) => selectedDead.has(id))
  const hasDeadSelection = selectedDeadIds.length > 0
  const someDeadSelected = shownDeadIds.some((id) => selectedDead.has(id))

  const toggleDeadSelection = (id: string) =>
    setSelectedDead((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const toggleSelectAllDead = (checked: boolean) =>
    setSelectedDead(checked ? new Set(shownDeadIds) : new Set())

  // Archive asks first and reports what it did: select-all plus one
  // click used to retire the whole list silently.
  const handleArchive = async () => {
    const ids = selectedDeadIds
    if (ids.length === 0) return
    const ok = await askInTurn({
      title: 'Archive missing events',
      message: `Archive ${countOf(ids.length, 'planned event', 'planned events')}? Archived events leave the active plan and stop counting towards Coverage.`,
      confirmLabel: 'Archive',
      variant: 'danger',
    })
    if (!ok) return
    setArchiveNotice(null)
    archiveMutation.mutate(ids)
  }

  return {
    deadQuery,
    dead,
    allDeadItems,
    deadItems,
    shownDeadItems,
    deadPlaceholders,
    deadTypesDiffer,
    grouped,
    selectedDead,
    selectedDeadIds,
    allDeadSelected,
    hasDeadSelection,
    someDeadSelected,
    archivePending: archiveMutation.isPending,
    archiveNotice,
    deadError,
    resetPage: () => setDeadShown(PAGE_SIZE),
    resetSelection: () => {
      setDeadShown(PAGE_SIZE)
      setSelectedDead(new Set())
    },
    showMore: () => setDeadShown((shown) => shown + PAGE_SIZE),
    toggleDeadSelection,
    toggleSelectAllDead,
    handleArchive,
  }
}
