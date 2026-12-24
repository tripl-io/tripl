import { useCallback, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { usersApi } from '@/api/users'
import type { ConfirmOptions } from '@/hooks/useConfirm'
import { useOwnerCandidates } from '@/hooks/useOwnerCandidates'
import { usersKey } from '@/lib/queryKeys'
import type { EventListItem } from '@/types'
import {
  HEALTH_COL_KEY,
  shownColumnKey,
  typeSpecificFieldKeys,
  useColumnVisibility,
  withDefaultHidden,
} from '../useColumnVisibility'
import { useCreatedEventsHighlight } from '../useCreatedEventsHighlight'
import { useEventMutations } from '../useEventMutations'
import { useEventRowActions } from '../useEventRowActions'
import { useEventRowMetrics } from '../useEventRowMetrics'
import { useEventsDndSensors } from '../useEventsDndSensors'
import {
  filterEventsByColumns,
  resolveFieldValue,
  resolveMetaValue,
  useEventsFiltering,
} from '../useEventsFiltering'
import { useEventsHealth } from '../useEventsHealth'
import { useEventsPageData } from '../useEventsPageData'
import { useEventsQuery } from '../useEventsQuery'
import { useEventsSelection } from '../useEventsSelection'
import { useEventRowSignals, useEventsSignals } from '../useEventsSignals'
import { useEventsTableOverflow } from '../useEventsTableOverflow'
import { useEventsTableVirtualization } from '../useEventsTableVirtualization'
import { useEventsViewState } from '../useEventsViewState'
import { useSavedViews } from '../useSavedViews'
import { unappliedChartFilters } from '../utils'
import { computeTypeDrifts, useHealthRows } from './eventsListHelpers'

export function useEventsListState({
  slug,
  activeTab,
  branchId,
  canWrite,
  openEvent,
  confirm,
}: {
  slug: string | undefined
  activeTab: string
  branchId: string | null
  canWrite: boolean
  openEvent: (ev: EventListItem) => void
  confirm: (opts: ConfirmOptions) => Promise<boolean>
}) {
  const usersQuery = useQuery({ queryKey: usersKey(), queryFn: () => usersApi.list() })
  // The bulk bar offers project members only; rows still name owners from the roster.
  const owners = useOwnerCandidates(slug, { enabled: canWrite })
  // The status rides along so a row can tell an owner it cannot name yet from
  // an event nobody owns.
  const usersById = useMemo(
    () =>
      Object.assign(
        new Map(
          (usersQuery.data ?? []).map((u) => [u.id, { name: u.name, email: u.email }]),
        ),
        { status: usersQuery.status },
      ),
    [usersQuery.data, usersQuery.status],
  )
  const [expandedCell, setExpandedCell] = useState<string | null>(null)
  const {
    hiddenColumns: storedHiddenColumns,
    toggleColumn: toggleStoredColumn,
    updateColumns,
    colMenuOpen,
    setColMenuOpen,
  } = useColumnVisibility()
  const savedViewsState = useSavedViews({ slug, activeTab, confirm })
  const pageData = useEventsPageData({ slug, branchId })
  const { eventTypes, eventTypesLoaded, metaFields, dataError, refetchPageData } = pageData
  const queryState = useEventsQuery({ slug, activeTab, eventTypes, eventTypesLoaded, branchId })
  const {
    search,
    filterStatuses,
    filterTag,
    filterSilentDays,
    filterReviewed,
    filterOpenQuestions,
    filterOwnedByMe,
    filterNeedsOwner,
    filterProperty,
    sort,
    fieldFilters,
    metaFilters,
    debouncedSearch,
    debouncedFieldFilters,
    debouncedMetaFilters,
    filterEtId,
    queryStatuses,
    serverFilters,
    eventsQuery,
    reportFirstPageInView,
    rawEvents,
    total,
  } = queryState
  const signalsState = useEventsSignals({ slug })
  const activeEt = useMemo(
    () => eventTypes.find(e => e.name === activeTab) ?? null,
    [activeTab, eventTypes],
  )
  const filteringState = useEventsFiltering({
    rawEvents,
    eventTypes,
    metaFields,
    activeEt,
    debouncedFieldFilters,
    debouncedMetaFilters,
  })
  const { fieldColumns, allFieldDefs, events } = filteringState

  // On the All and queue tabs, a field only some types define starts hidden:
  // it was a column of dashes for every other type. The Columns menu
  // still lists it, and ticking it there is remembered like any other choice.
  // A column with an active filter (an `f.<name>` from a link or saved view)
  // stays out of that default: hiding its header, where the filter is shown
  // and edited, left the rows narrowed by something the reader could not see.
  const typeSpecificFields = useMemo(() => {
    if (activeEt) return new Set<string>()
    const keys = typeSpecificFieldKeys(eventTypes, fieldColumns)
    for (const column of fieldColumns) {
      if ((fieldFilters[column.name] ?? '') !== '') keys.delete(`f:${column.id}`)
    }
    return keys
  }, [activeEt, eventTypes, fieldColumns, fieldFilters])
  const hiddenColumns = useMemo(
    () => withDefaultHidden(storedHiddenColumns, typeSpecificFields),
    [storedHiddenColumns, typeSpecificFields],
  )
  const toggleColumn = useCallback(
    (key: string) => {
      if (!typeSpecificFields.has(key)) {
        toggleStoredColumn(key)
        return
      }
      if (hiddenColumns.has(key)) updateColumns([shownColumnKey(key)], [key])
      else updateColumns([], [shownColumnKey(key)])
    },
    [hiddenColumns, toggleStoredColumn, typeSpecificFields, updateColumns],
  )

  const viewState = useEventsViewState({
    slug: slug ?? '',
    activeTab,
    activeEt,
    eventTypeSignals: signalsState.eventTypeSignals,
    fieldColumns,
    fieldFilters,
    filterStatuses,
    filterSilentDays,
    filterReviewed,
    filterOpenQuestions,
    filterOwnedByMe,
    filterNeedsOwner,
    filterProperty,
    filterTag,
    hiddenColumns,
    metaFields,
    metaFilters,
    projectTotalSignal: signalsState.projectTotalSignal,
  })

  // A selection belongs to the result set it was made in: a new tab, branch
  // or server filter drops it. Sort order is not part of it: it reorders the
  // same set, so switching sort keeps the selection.
  const selectionScopeKey = JSON.stringify([activeTab, branchId, { ...serverFilters, order_by: undefined }])
  const selection = useEventsSelection({ events, scopeKey: selectionScopeKey })

  // A "Select all matching" answer is only wanted for the view it was asked in,
  // column filters included: they decide which rows it keeps.
  const sweepKey = JSON.stringify([
    slug,
    selectionScopeKey,
    fieldFilters,
    metaFilters,
    debouncedFieldFilters,
    debouncedMetaFilters,
  ])

  const mutations = useEventMutations({
    slug,
    branchId,
    onBulkDeleteSuccess: selection.clearSelection,
    onBulkUpdateSuccess: selection.clearSelection,
  })

  // Drag-reorder renumbers the catalog order of the rows it is sent, so it is
  // only offered while the rows ARE in catalog order. Under "Busiest first" one
  // small drag rewrote the manual order of every loaded row into volume order,
  // with nothing visible changing. Filters and search keep catalog
  // order, so a drag among the rows they leave still means what it shows.
  // The same goes for "Least healthy first" (F15, #268).
  const canReorder = canWrite && sort === 'catalog'

  // Health scores exist for the main plan's non-archived events only: a branch
  // gets neither the column nor the sort, and the Archived tab no column of
  // dashes. The Columns menu governs it everywhere else.
  const healthAvailable = !branchId
  const hideHealth =
    !healthAvailable || activeTab === 'archived' || hiddenColumns.has(HEALTH_COL_KEY)
  const colCount = viewState.colCount + (hideHealth ? 0 : 1)

  // Column filters now run on the server (`field_filter` / `meta_filter`), so
  // `rawEvents` already contains matching rows and `events.length === rawEvents.length`.
  // Client-side filtering only activates when rows were actually dropped (e.g.
  // a stale cache page or a mock fixture ignoring query params).
  const isClientFiltered = events.length < rawEvents.length
  const dndSensors = useEventsDndSensors()

  // Lives on the page, not in EventsTable: the off-screen column count it
  // measures is reported by the toolbar's Columns chip, which renders above the
  // table.
  const { tableRef, offscreenColumnCount } = useEventsTableOverflow()
  const virtualization = useEventsTableVirtualization({
    events,
    total,
    eventsQuery,
    isClientFiltered,
    reportFirstPageInView,
  })

  // What the form the reader just left created: scrolled to and marked, so a
  // new row is not lost in a long catalog.
  const createdIds = useCreatedEventsHighlight({
    slug,
    events,
    virtualize: virtualization.virtualize,
    scrollToIndex: virtualization.scrollToIndex,
    scrollRef: virtualization.tableScrollRef,
  })
  const onToggleExpandedCell = useCallback((cellKey: string | null) => {
    setExpandedCell(prev => (prev === cellKey ? null : cellKey))
  }, [])
  const { handleDragEnd, onRowAction } = useEventRowActions({
    openEvent,
    mutations,
    visibleEventIds: selection.visibleEventIds,
    selectedSet: selection.selectedSet,
    canReorder,
  })

  const eventSignals = useEventRowSignals({ slug, events, virtualItems: virtualization.virtualItems })
  const healthRows = useHealthRows(
    events,
    rawEvents,
    virtualization.isScanningForMatches && !eventsQuery.isFetchNextPageError,
  )
  const healthByEvent = useEventsHealth({ slug, events: healthRows, enabled: !hideHealth })
  const typeDrifts = useMemo(
    () => computeTypeDrifts(eventTypes, rawEvents),
    [eventTypes, rawEvents],
  )
  const shownTypeDrifts = useMemo(
    () => (activeEt ? typeDrifts.filter(d => d.eventTypeId === activeEt.id) : typeDrifts),
    [activeEt, typeDrifts],
  )

  // The per-column field/meta filters are client-side; the server sweeps below
  // know only the server filters. Everything that acts on "the current view"
  // beyond the loaded rows — select-all, CSV — re-applies them through this one
  // function, so the view the table shows is the view they act on. The full
  // column sets, not the visible ones: hiding a column in the picker does not
  // clear its filter, and the table still narrows by it.
  const applyColumnFilters = useCallback(
    (rows: EventListItem[]) =>
      filterEventsByColumns(rows, {
        fieldColumns,
        metaFields,
        fieldFilters: debouncedFieldFilters,
        metaFilters: debouncedMetaFilters,
        getFieldValue: (event, col) => resolveFieldValue(event, col, allFieldDefs),
        getMetaValue: resolveMetaValue,
      }),
    [allFieldDefs, debouncedFieldFilters, debouncedMetaFilters, fieldColumns, metaFields],
  )

  const rowMetrics = useEventRowMetrics({
    slug,
    events,
    eventSignals,
    // Sparkline metrics are fetched only for the rows on screen: filling the
    // column for every accumulated row was the events page's dominant cost.
    virtualItems: virtualization.virtualItems,
  })
  const retryLoad = useCallback(() => {
    void Promise.all([eventsQuery.refetch(), ...refetchPageData()])
  }, [eventsQuery, refetchPageData])
  const blockingError = eventsQuery.error ?? dataError

  // Held stable so a scroll of the table, which re-renders this page as the
  // virtual window moves, does not redraw the chart.
  const chartFilters = useMemo(
    () => ({ filterEtId, debouncedSearch, queryStatuses, filterTag }),
    [filterEtId, debouncedSearch, queryStatuses, filterTag],
  )
  const hasColumnFilters =
    Object.values(fieldFilters).some(Boolean) || Object.values(metaFilters).some(Boolean)
  const chartUnappliedFilters = useMemo(
    () =>
      unappliedChartFilters({
        filterSilentDays,
        filterReviewed,
        filterOpenQuestions,
        filterOwnedByMe,
        filterNeedsOwner,
        filterProperty,
        hasColumnFilters,
      }),
    [
      filterSilentDays,
      filterReviewed,
      filterOpenQuestions,
      filterOwnedByMe,
      filterNeedsOwner,
      filterProperty,
      hasColumnFilters,
    ],
  )

  // A project with no events yet has nothing to filter, sort, column, or chart,
  // so the page is a first-run empty state instead: no toolbar, no stat strip,
  // no volume card and no table frame. Guard on the *unfiltered* result:
  // an active filter or search that merely matches nothing on a populated
  // project must keep the full toolbar so the user can still clear it.
  //
  // Also gate on the events query having SETTLED: `total` is 0 while it loads, so
  // without this a populated project would flash the minimal toolbar on every
  // cold load before snapping to the full one. `total` is the
  // branch-aware server count (not the main-branch project summary), so this stays
  // correct on working branches; the one accepted edge is an archived-only "all"
  // tab reading 0, recoverable via the tab bar.
  //
  // Only on the "all" tab: an empty Review queue, Archived tab or type tab is an
  // empty slice of a populated project, and collapsing there took away saved
  // views, columns, sort, export and "Add many events".
  // Only for an unfiltered page that has arrived: clearing a search that
  // matched nothing keeps that empty page on screen, through the debounce and
  // the refetch, and reading it as an empty project swapped the toolbar out and
  // took focus from the search box (the next "c" then opened a new event).
  const hasNoEvents =
    activeTab === 'all' &&
    eventsQuery.isSuccess &&
    !eventsQuery.isPlaceholderData &&
    total === 0 &&
    !viewState.hasActiveFilters &&
    !search &&
    !debouncedSearch

  return {
    owners,
    usersById,
    expandedCell,
    colMenuOpen,
    setColMenuOpen,
    savedViewsState,
    pageData,
    queryState,
    signalsState,
    activeEt,
    filteringState,
    hiddenColumns,
    toggleColumn,
    viewState,
    selection,
    sweepKey,
    mutations,
    canReorder,
    healthAvailable,
    hideHealth,
    colCount,
    isClientFiltered,
    dndSensors,
    tableRef,
    offscreenColumnCount,
    virtualization,
    createdIds,
    onToggleExpandedCell,
    handleDragEnd,
    onRowAction,
    healthByEvent,
    shownTypeDrifts,
    applyColumnFilters,
    rowMetrics,
    retryLoad,
    blockingError,
    chartFilters,
    chartUnappliedFilters,
    hasNoEvents,
  }
}
