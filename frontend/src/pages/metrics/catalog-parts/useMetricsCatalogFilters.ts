import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { factTablesApi } from '@/api/factTables'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { factTablesKey } from '@/lib/queryKeys'
import { METRIC_KINDS, METRIC_STATUSES, type MetricKind, type MetricStatus } from '@/types'
import {
  SEARCH_URL_WRITE_MS,
  SIGNAL_FILTERS,
  type FilterParam,
  type ReviewFilter,
  type SignalFilter,
} from './metricsCatalogHelpers'

export function useMetricsCatalogFilters(slug?: string) {
  // Every filter lives in the URL rather than in component state: each kind is
  // deep-linkable (the demo's "metric building blocks" link to Fact / SQL /
  // Event composition), and opening a metric then pressing Back
  // returns to the same search, status and signal slice instead of a reset
  // catalog. Unknown values fall back to "no filter" rather than
  // querying a bogus one. Writes replace the history entry, so typing a search
  // does not bury the previous page under one entry per keystroke.
  const [searchParams, setSearchParams] = useSearchParams()
  const kindParam = searchParams.get('kind')
  const kindFilter: '' | MetricKind = METRIC_KINDS.includes(kindParam as MetricKind)
    ? (kindParam as MetricKind)
    : ''
  const statusParam = searchParams.get('status')
  const statusFilter: '' | MetricStatus = METRIC_STATUSES.includes(statusParam as MetricStatus)
    ? (statusParam as MetricStatus)
    : ''
  // Review status is a server-side filter like status and kind.
  const reviewParam = searchParams.get('review')
  const reviewFilter: '' | ReviewFilter =
    reviewParam === 'reviewed' || reviewParam === 'unreviewed' ? reviewParam : ''
  // Client-side derived filter driven by the operational stat cells; layered on
  // top of the server-side status/kind/search filters.
  const signalParam = searchParams.get('signal')
  const signalFilter: SignalFilter | null = SIGNAL_FILTERS.includes(signalParam as SignalFilter)
    ? (signalParam as SignalFilter)
    : null
  // The metrics that read one fact table, from its "Used by" link on the fact
  // tables list (F7). Server-side, like status and kind; it has no control of
  // its own in the bar, only a chip that clears it.
  const factTableFilter = searchParams.get('fact_table') ?? ''
  const factTablesQuery = useQuery({
    queryKey: factTablesKey(slug),
    queryFn: () => factTablesApi.list(slug!),
    enabled: !!slug && !!factTableFilter,
    meta: SILENT_ERROR_META,
  })
  const factTableName =
    factTablesQuery.data?.items.find(table => table.id === factTableFilter)?.display_name
    ?? 'a fact table'
  // The search box keeps its own text and writes the settled value to the URL.
  // Bound straight to `q`, every keystroke went through an async navigation
  // that commits in a transition: React reset the DOM value to the old `q` in
  // between, so the caret jumped to the end, IME composition broke and fast
  // typing lost characters. The URL still wins when it changes from outside
  // (Back, Clear filters): `writtenSearch` is the last `q` this box wrote, so
  // its own write landing is not mistaken for an outside change.
  const urlSearch = searchParams.get('q') ?? ''
  const [searchInput, setSearchInput] = useState(urlSearch)
  const [writtenSearch, setWrittenSearch] = useState(urlSearch)
  const [seenUrlSearch, setSeenUrlSearch] = useState(urlSearch)
  if (urlSearch !== seenUrlSearch) {
    setSeenUrlSearch(urlSearch)
    if (urlSearch !== writtenSearch) {
      setWrittenSearch(urlSearch)
      setSearchInput(urlSearch)
    }
  }
  const searchWriteTimer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(searchWriteTimer.current), [])
  const setFilterParams = (patch: Partial<Record<FilterParam, string | null>>) => {
    setSearchParams(
      (previous) => {
        const params = new URLSearchParams(previous)
        for (const [key, value] of Object.entries(patch)) {
          if (value) params.set(key, value)
          else params.delete(key)
        }
        return params
      },
      { replace: true },
    )
  }
  // The pending search write runs after the render that scheduled it, and the
  // updater above patches the address of the render it was made in: the timer
  // takes the newest one, so it cannot put back an address left since.
  const latestSetFilterParams = useRef(setFilterParams)
  useLayoutEffect(() => {
    latestSetFilterParams.current = setFilterParams
  })
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(new Set())
  // Returns the same empty set, so clearing nothing re-renders no row.
  const clearSelection = () => setSelectedIds(prev => (prev.size === 0 ? prev : new Set()))
  // Every filter but the search goes through here. Text typed less than a pause
  // ago goes along in the same write; written on its own later, it would drop
  // the filter just picked.
  const applyFilter = (patch: Partial<Record<Exclude<FilterParam, 'q'>, string | null>>) => {
    clearSelection()
    window.clearTimeout(searchWriteTimer.current)
    setWrittenSearch(searchInput)
    setFilterParams({ q: searchInput, ...patch })
  }
  const search = useDebouncedValue(searchInput, SEARCH_URL_WRITE_MS)

  // Stable, like everything else a row is given: rows are memoized, and a
  // catalog can hold hundreds of them.
  const toggleSelected = useCallback((id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }, [setSelectedIds])

  // Filter/search changes swap the visible set; carrying hidden selections
  // across views would let a later bulk action silently hit rows the user
  // no longer sees — so every view change starts with a clean slate. A
  // server-side filter change also swaps the loaded set out from under the
  // client-side signal filter, so it drops that too.
  const setServerFilter = (param: Exclude<FilterParam, 'signal' | 'q'>, value: string) => {
    applyFilter({ [param]: value, signal: null })
  }
  // Toggling a stat cell filters the table to that operational slice; clicking
  // the active one clears it. Every view change starts with a clean selection
  // so a later bulk action can't hit hidden rows.
  const changeSearch = (value: string) => {
    clearSelection()
    setSearchInput(value)
    window.clearTimeout(searchWriteTimer.current)
    searchWriteTimer.current = window.setTimeout(() => {
      setWrittenSearch(value)
      latestSetFilterParams.current({ q: value, signal: null })
    }, SEARCH_URL_WRITE_MS)
  }
  const toggleSignalFilter = (filter: SignalFilter) => {
    applyFilter({ signal: signalFilter === filter ? null : filter })
  }
  const clearFilters = () => {
    clearSelection()
    window.clearTimeout(searchWriteTimer.current)
    setSearchInput('')
    setWrittenSearch('')
    setFilterParams({ q: null, status: null, kind: null, review: null, signal: null, fact_table: null })
  }

  return {
    kindFilter,
    statusFilter,
    reviewFilter,
    signalFilter,
    factTableFilter,
    factTableName,
    searchInput,
    search,
    selectedIds,
    setSelectedIds,
    toggleSelected,
    setServerFilter,
    changeSearch,
    toggleSignalFilter,
    clearFilters,
  }
}
