import { useEffect, useMemo, useRef } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query'

import { alertingApi } from '@/api/alerting'
import { ApiError } from '@/api/client'
import { eventTypesApi } from '@/api/eventTypes'
import { projectsApi } from '@/api/projects'
import { scansApi } from '@/api/scans'
import { isNotFoundError } from '@/components/states'
import { SILENT_ERROR_META, surfaceError } from '@/lib/errorFeedback'
import {
  alertDeliveriesAnyKey,
  alertDeliveriesPageKey,
  alertDeliveryKey,
  alertDestinationsKey,
  alertInboxGroupItemKey,
  alertInboxListKey,
  projectEventTypesKey,
  projectKey,
  scansKey,
} from '@/lib/queryKeys'
import { useAdaptiveRefetchInterval } from '@/realtime/streamContext'

import type { InboxStatusFilter } from '../AlertingInbox'
import type { DeliveryFilters } from '../deliveryFilters'
import { inboxFilterQuery, type InboxFilterState } from '../inboxFilters'
import { listPageRequest, nextListPageParam, type ListPageParam } from '../listPaging'

import { DELIVERY_PAGE_SIZE, INBOX_PAGE_SIZE, type AlertingSection } from './sections'

export function useAlertingQueries({
  slug,
  section,
  focusDeliveryId,
  focusIncidentId,
  deliveryFilters,
  deliveryOffset,
  inboxStatus,
  inboxFilters,
  searchParams,
}: {
  slug: string
  section: AlertingSection
  focusDeliveryId?: string
  focusIncidentId?: string
  deliveryFilters: DeliveryFilters
  deliveryOffset: number
  inboxStatus: InboxStatusFilter
  inboxFilters: InboxFilterState
  searchParams: URLSearchParams
}) {
  const destinationsQuery = useQuery({
    queryKey: alertDestinationsKey(slug),
    queryFn: () => alertingApi.listDestinations(slug),
    // Its failure is rendered in place of the sections that read it (below),
    // so the global toast would only say it twice.
    meta: SILENT_ERROR_META,
  })
  const { data: destinations = [] } = destinationsQuery
  // "Loaded" means there IS a list, not that the last request succeeded: a
  // failed background refetch (every alerting write invalidates this query)
  // keeps the cached list but flips the query to `isError`, and keying on that
  // flag swapped a populated section — and any rule editor open inside it — for
  // an error panel (the same reasoning as `surfaceQueryError`).
  const destinationsLoaded = destinationsQuery.data !== undefined
  const { data: project } = useQuery({
    queryKey: projectKey(slug),
    queryFn: () => projectsApi.get(slug),
  })
  const { data: eventTypes = [] } = useQuery({
    queryKey: projectEventTypesKey(slug),
    queryFn: () => eventTypesApi.list(slug),
    // Read only by the rule editor's filter rows, which moved to Monitors with
    // the rest of the rule form.
    enabled: section === 'monitors',
  })
  const scansQuery = useQuery({
    queryKey: scansKey(slug),
    queryFn: () => scansApi.list(slug),
    // Read by the rule editor's scan binding and by the audit filter bar — and
    // by nothing on the Inbox, which fired this request on every load and never
    // looked at the answer.
    enabled: section === 'monitors' || section === 'audit',
  })
  const { data: scans = [], isSuccess: scansLoaded } = scansQuery
  // A failed scan list is not "still loading": without this the Scan setting
  // read "…" and the editor offered "Loading scans…" forever.
  const scansFailed = scansQuery.isError && scansQuery.data === undefined
  // A `?scan=` naming a scan this project does not have (deleted since the link
  // was written, or hand-edited) reads as "All" rather than as a permanently
  // empty audit log — the same degradation AnomaliesPage applies to its facet.
  // Gated on `scansLoaded` so a valid filter is not dropped during the in-flight
  // window when `scans` is still the `[]` default.
  const scanFilterIsKnown =
    !scansLoaded || scans.some(scan => scan.id === deliveryFilters.scan_config_id)
  const activeDeliveryFilters = scanFilterIsKnown
    ? deliveryFilters
    : { ...deliveryFilters, scan_config_id: '' }
  const deliveriesQuery = useQuery({
    queryKey: alertDeliveriesPageKey(slug, activeDeliveryFilters, deliveryOffset),
    queryFn: () => alertingApi.listDeliveries(slug, {
      ...activeDeliveryFilters,
      status: activeDeliveryFilters.status || undefined,
      channel: activeDeliveryFilters.channel || undefined,
      destination_id: activeDeliveryFilters.destination_id || undefined,
      rule_id: activeDeliveryFilters.rule_id || undefined,
      scan_config_id: activeDeliveryFilters.scan_config_id || undefined,
      date_from: activeDeliveryFilters.date_from || undefined,
      date_to: activeDeliveryFilters.date_to || undefined,
      limit: DELIVERY_PAGE_SIZE,
      offset: deliveryOffset,
    }),
    // Audit is the only reader — the pinned deep-linked row and the table. It
    // was left ungated because it used to feed the guided-setup gate too; that
    // now has its own unfiltered probe below, so nothing outside Audit needs it.
    enabled: section === 'audit',
    // Paging and filtering must not blank the table they are steering: without
    // this the rows vanish on every step and the panel's own three-way state
    // reports "loading" over a list the reader was reading.
    placeholderData: keepPreviousData,
  })
  const {
    data: deliveries,
    isLoading: deliveriesLoading,
    isError: deliveriesFailed,
    isPlaceholderData: deliveriesPlaceholder,
  } = deliveriesQuery
  // Has this project EVER delivered, asked WITHOUT the audit filters.
  //
  // The gate below decides whether the whole page collapses into guided setup,
  // and reading it off the filtered query made that a trap: on a project whose
  // destinations were deleted but whose delivery history remains, an audit
  // filter matching nothing drove `total` to 0, the page replaced itself with
  // the setup checklist — and the filter bar that caused it went with it, so
  // there was nothing left to undo. One row is enough to answer the question.
  const { data: everDelivered, isSuccess: deliveryProbeAnswered } = useQuery({
    queryKey: alertDeliveriesAnyKey(slug),
    queryFn: () => alertingApi.listDeliveries(slug, { limit: 1 }),
  })
  // A deep link from an alert message names ONE delivery, and that delivery
  // may be older than the 50 rows the audit list carries or excluded by the
  // active filters. Fetching it by id and pinning it above the list is what
  // makes the link outlive the list: without this the reader lands on an audit
  // page that does not contain the row the message told them to look at.
  const { data: focusedDelivery, error: deliveryError } = useQuery({
    queryKey: alertDeliveryKey(slug, focusDeliveryId),
    queryFn: () => alertingApi.getDelivery(slug, focusDeliveryId!),
    // Audit is the only section that renders it, so it is not worth a request
    // while the reader is on another one.
    enabled: !!focusDeliveryId && section === 'audit',
    // A 404 is not necessarily an error: `/alerting/:itemId` also receives
    // incident ids (from `#incident-` anchors). Silent, so the fallback below
    // can decide whether the reader gets a toast at all.
    meta: SILENT_ERROR_META,
    retry: (count, error) =>
      !(error instanceof ApiError && error.status === 404) && count < 3,
  })
  const deliveryNotFound =
    deliveryError instanceof ApiError && deliveryError.status === 404
  const { data: itemAsIncident, isError: itemIsNotIncident } = useQuery({
    queryKey: alertInboxGroupItemKey(slug, focusDeliveryId),
    queryFn: () => alertingApi.getInboxGroup(slug, focusDeliveryId!),
    enabled: !!focusDeliveryId && !focusIncidentId && deliveryNotFound,
    meta: SILENT_ERROR_META,
    retry: false,
  })
  const navigate = useNavigate()
  const { pathname } = useLocation()
  // The id was an incident's: move it to `?incident=` so the Inbox opens that
  // card, instead of an error toast on a Delivery log that has no such row.
  useEffect(() => {
    if (!itemAsIncident || !focusDeliveryId) return
    const params = new URLSearchParams(searchParams)
    params.set('incident', focusDeliveryId)
    params.delete('section')
    navigate(
      { pathname: pathname.replace(/\/[^/]+\/?$/, ''), search: `?${params.toString()}` },
      { replace: true },
    )
  }, [itemAsIncident, focusDeliveryId, navigate, pathname, searchParams])
  // Neither a delivery nor an incident: say so once.
  useEffect(() => {
    if (deliveryNotFound && itemIsNotIncident) surfaceError(deliveryError)
  }, [deliveryNotFound, itemIsNotIncident, deliveryError])
  const pinnedDelivery = focusedDelivery
    && !deliveries?.items.some(item => item.id === focusedDelivery.id)
    ? focusedDelivery
    : null

  const inboxRequest = inboxFilterQuery(inboxFilters, inboxStatus)
  // Spread into the key, not the state object: two states that ask the server
  // the same question must share one cache entry, and only the request says
  // which those are (a blank search box and a whitespace one, for instance).
  const inboxKey = alertInboxListKey(slug, inboxStatus, inboxRequest)
  // The same hook and the same cadence as RoutingRulesPanel, deliberately: the
  // page held open during an incident showed a live CONFIGURATION panel beside a
  // frozen triage queue — a new incident never appeared and a colleague's Ack
  // never showed, while the action endpoint writes status blind and commits over
  // it. Sharing `useAdaptiveRefetchInterval` is what stops the
  // two from drifting apart again, and it already answers `false` while the SSE
  // stream is live or the tab is hidden.
  const inboxRefetchInterval = useAdaptiveRefetchInterval({ activeMs: 60_000 })
  // Paged, not a single fixed slice. The 20 newest incidents were the ONLY 20
  // an operator could reach, and status is not part of the server sort key, so
  // acting on all of them did not reveal the 21st — the tail was cleared only
  // by ageing out of the 30-day window. Offset lives in the page
  // param rather than in component state, so "Load more" appends instead of
  // replacing and "Showing N of M" can be honest. Invalidation still matches on
  // the `['alertInbox', slug]` prefix.
  const inboxQuery = useInfiniteQuery({
    queryKey: inboxKey,
    queryFn: ({ pageParam }) =>
      alertingApi.listInbox(slug, {
        ...inboxRequest,
        ...listPageRequest(pageParam),
        limit: INBOX_PAGE_SIZE,
      }),
    initialPageParam: 0 as ListPageParam,
    // Continues by the server's keyset cursor, so a card that sorts
    // down past the page seam between two requests is still served.
    getNextPageParam: nextListPageParam,
    // Only the Inbox section reads this. Splitting the page is what makes the
    // saving possible — before it, every section was on screen at once.
    enabled: section === 'inbox',
    refetchInterval: inboxRefetchInterval,
  })
  const inbox = useMemo(() => {
    const pages = inboxQuery.data?.pages
    const firstPage = pages?.[0]
    if (!pages || !firstPage) return undefined
    // `total` is the FILTERED total the first page reported, which is what
    // "of M" has to mean once a status filter is on.
    //
    // `window_truncated_at` comes from the same page for the same reason: it is
    // a fact about the whole source load, not about the slice, so every page
    // reports the same one and reducing over them could only invent a
    // disagreement.
    //
    // De-duplicated by id, keeping the first. Pages continue by the
    // server's keyset cursor, so a row that sorted DOWN past the seam is still
    // served — but it may then also sit on an earlier page that has not
    // refetched yet: two cards under one React key, and a selection model that
    // assumes each id appears once. The first copy is the one in place.
    const seen = new Set<string>()
    const items = pages.flatMap(page =>
      page.items.filter(item => {
        if (seen.has(item.correlation_group_id)) return false
        seen.add(item.correlation_group_id)
        return true
      }),
    )
    // `next_cursor` is the LAST page's: it is where "Load more" continues.
    return {
      items,
      total: firstPage.total,
      // The per-status counts the Status filter shows on each option.
      // A fact about the filtered source like `total`, so the first page's.
      status_counts: firstPage.status_counts,
      window_truncated_at: firstPage.window_truncated_at,
      next_cursor: pages[pages.length - 1]?.next_cursor ?? null,
    }
  }, [inboxQuery.data])
  // A Telegram alert names its incident, and `?incident=` only pre-expanded a
  // card it never fetched — so a link to anything outside the newest page
  // rendered nothing at all: no card, no banner, no explanation.
  // Fetched by id through the route that ignores the 30-day list window, and
  // pinned, exactly as the deep-linked delivery above already is.
  const focusedIncidentQuery = useQuery({
    queryKey: alertInboxGroupItemKey(slug, focusIncidentId),
    queryFn: () => alertingApi.getInboxGroup(slug, focusIncidentId!),
    enabled: !!focusIncidentId && section === 'inbox',
    // The list's cadence: a pinned card must not stay "Open" beside a list that
    // already shows a colleague's action. A 404 is final, so it ends the poll.
    refetchInterval: query => (isNotFoundError(query.state.error) ? false : inboxRefetchInterval),
    // Reported below, once: a query with no data would otherwise toast again on
    // every poll and every invalidation.
    meta: SILENT_ERROR_META,
  })
  const focusedIncident = focusedIncidentQuery.data
  const focusedIncidentLoadError =
    focusedIncident === undefined ? focusedIncidentQuery.error : null
  const reportedIncidentId = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (!focusedIncidentLoadError || reportedIncidentId.current === focusIncidentId) return
    reportedIncidentId.current = focusIncidentId
    surfaceError(focusedIncidentLoadError)
  }, [focusedIncidentLoadError, focusIncidentId])
  // A 404 on a refetch keeps the old data, and every button on it would 404 too.
  const pinnedIncident = focusedIncident
    && !isNotFoundError(focusedIncidentQuery.error)
    && !inbox?.items.some(
      item => item.correlation_group_id === focusedIncident.correlation_group_id,
    )
    ? focusedIncident
    : null

  return {
    destinationsQuery,
    destinations,
    destinationsLoaded,
    project,
    eventTypes,
    scans,
    scansLoaded,
    scansFailed,
    activeDeliveryFilters,
    deliveriesQuery,
    deliveries,
    deliveriesLoading,
    deliveriesFailed,
    deliveriesPlaceholder,
    everDelivered,
    deliveryProbeAnswered,
    pinnedDelivery,
    inboxKey,
    inboxRefetchInterval,
    inboxQuery,
    inbox,
    pinnedIncident,
  }
}
