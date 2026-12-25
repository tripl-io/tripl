import { useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'

import { ALERT_INBOX_STATUSES } from '@/lib/alertStatus'

import type { InboxStatusFilter } from '../AlertingInbox'
import {
  DELIVERY_FILTER_PARAM_KEYS,
  DELIVERY_OFFSET_PARAM,
  readDeliveryFilters,
  readDeliveryOffset,
  writeDeliveryFilters,
  type DeliveryFilters,
} from '../deliveryFilters'
import {
  INBOX_ALL_STATUS_PARAM,
  INBOX_DEFAULT_STATUS,
  INBOX_FILTER_PARAM_KEYS,
  readInboxFilters,
  writeInboxFilters,
  type InboxFilterState,
} from '../inboxFilters'

import { ALERTING_SECTIONS, SECTION_ALIASES, type AlertingSection } from './sections'

export function useAlertingUrlState({
  focusDeliveryId,
  focusScanId,
  focusIncidentId,
}: {
  focusDeliveryId?: string
  focusScanId?: string
  focusIncidentId?: string
}) {
  // Section lives in a QUERY param, not a path segment. The second segment of
  // /p/:slug/settings/:tab/:itemId is the delivery id an alert link carries, and
  // it is the only linkable shape the backend can emit — urls.py returns no link
  // at all without one — so a section name there would collide with every link
  // already sitting in someone's Telegram history.
  //
  // Declared above the queries because several of them are gated on it: a
  // section that is not on screen should not cost a request.
  const [searchParams, setSearchParams] = useSearchParams()
  // The names the tabs show are accepted too: a link written from the UI's own
  // words (`?section=rules`, `?section=deliveries`) otherwise fell to the
  // default tab. The keys stay `monitors` and `audit` because stored links use them.
  const rawSection = searchParams.get('section') ?? ''
  const requestedSection = Object.hasOwn(SECTION_ALIASES, rawSection) ? SECTION_ALIASES[rawSection] : rawSection
  const section: AlertingSection = (ALERTING_SECTIONS as readonly string[]).includes(
    requestedSection ?? '',
  )
    ? (requestedSection as AlertingSection)
    // No explicit section: land where the link can actually be answered. An
    // alert names its incident; an older one names only its delivery. An
    // unknown value degrades to the default rather than rendering nothing,
    // matching how `?scan=` is already treated below.
    : focusIncidentId
      ? 'inbox'
      : focusDeliveryId || focusScanId
        ? 'audit'
        : 'inbox'
  // NOT `{ replace: true }`. Replacing meant the section a reader arrived on
  // was overwritten the moment they moved off it: Back left the page entirely
  // instead of returning to the previous section, and a deep link's original
  // section was destroyed by the first click. Pushing makes the
  // strip behave like the navigation it looks like.
  const selectSection = (next: AlertingSection) =>
    setSearchParams(current => {
      const params = new URLSearchParams(current)
      params.set('section', next)
      return params
    })

  // The delivery log's filters and its page, in the URL beside the Inbox's.
  // They were component state, so opening a scope link from a
  // delivery and pressing Back lost both the filter and the page — the Inbox
  // moved its own filters to the URL for exactly that reason.
  // The scan filter is `?scan=` itself, which the route reads
  // and hands down as `focusScanId`: a scan run's "Alerts queued" counter links
  // with it, and it can change without remounting — deriving
  // from it, rather than seeding state once, is what keeps the two in step.
  const deliveryFilters = useMemo(
    () => readDeliveryFilters(searchParams, focusScanId),
    [searchParams, focusScanId],
  )
  // Where the delivery window starts. The offset indexes INTO the filtered
  // set, so every filter write drops it in the same navigation (below) — a
  // narrowing that shrinks the set below the offset would otherwise land the
  // reader on a blank page of a list that has rows.
  const deliveryOffset = readDeliveryOffset(searchParams)
  // `replace`, like the Inbox's filters: a filter flip is not a place Back
  // should stop. Pinned to `section=audit` because only the log writes these,
  // and a reader who arrived by `?scan=` alone was on the log by DEFAULT —
  // clearing that scan would otherwise have dropped them onto the Inbox.
  const setDeliveryFilters = (next: DeliveryFilters) =>
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        for (const key of DELIVERY_FILTER_PARAM_KEYS) params.delete(key)
        for (const [key, value] of Object.entries(writeDeliveryFilters(next))) params.set(key, value)
        params.set('section', 'audit')
        return params
      },
      { replace: true },
    )
  const setDeliveryOffset = (next: number) =>
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        if (next > 0) params.set(DELIVERY_OFFSET_PARAM, String(next))
        else params.delete(DELIVERY_OFFSET_PARAM)
        params.set('section', 'audit')
        return params
      },
      { replace: true },
    )

  // The status filter, in the URL beside `?section=` and `?scan=` rather than in
  // component state. An incident card links to its scope's
  // monitoring page — off this route entirely — so filtering to Open, opening
  // one to check the metric and pressing Back used to hand back all 93 again;
  // and the filtered queue could not be bookmarked or pasted to a colleague
  // while the two facets beside it could. `replace`, like `?scan=`: a filter flip
  // is not a place Back should stop, unlike `?section=`, which pushes.
  //
  // An unknown value degrades to "All" — the same rule `?section=` and `?scan=`
  // already apply. Changing it changes the query key, which starts a fresh first
  // page, so resetting the filter resets the offset by construction and no state
  // can be left pointing into a set that no longer exists.
  //
  // With no `?status=` the queue opens on Open: "All" mixed resolved,
  // muted and false-positive incidents into the triage list. All is then an
  // explicit `?status=all` (a bare `?status=` reads the same), so the default
  // is the absence of the key and a Clear returns to it.
  const requestedInboxStatus = searchParams.get('status')
  const inboxStatus: InboxStatusFilter =
    requestedInboxStatus === null
      ? INBOX_DEFAULT_STATUS
      : (ALERT_INBOX_STATUSES as readonly string[]).includes(requestedInboxStatus)
        ? (requestedInboxStatus as InboxStatusFilter)
        : ''
  const setInboxStatus = (next: InboxStatusFilter) =>
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        if (next === INBOX_DEFAULT_STATUS) params.delete('status')
        else params.set('status', next || INBOX_ALL_STATUS_PARAM)
        return params
      },
      { replace: true },
    )
  // Everything the reader narrowed the list to besides status, read from and
  // written to the URL exactly the way status is — so a filtered inbox is a
  // link, and changing a filter changes the query key and restarts paging at
  // offset 0 by construction.
  const inboxFilters = useMemo(() => readInboxFilters(searchParams), [searchParams])
  const setInboxFilters = (next: InboxFilterState) =>
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        for (const key of INBOX_FILTER_PARAM_KEYS) params.delete(key)
        for (const [key, value] of Object.entries(writeInboxFilters(next))) params.set(key, value)
        return params
      },
      { replace: true },
    )
  // Status and every other filter off, in one navigation — see
  // `AlertingInbox`'s `onClearAllFilters` for why two setter calls in one
  // click lost the first.
  // "Clear filters" returns to the default queue (Open); the empty state's
  // "Show all" asks for every status, which on an empty Open queue is the only
  // step that shows anything new.
  const resetInboxFilters = (status: string | null) =>
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        if (status === null) params.delete('status')
        else params.set('status', status)
        for (const key of INBOX_FILTER_PARAM_KEYS) params.delete(key)
        return params
      },
      { replace: true },
    )
  const clearAllInboxFilters = () => resetInboxFilters(null)
  const showAllInboxStatuses = () => resetInboxFilters(INBOX_ALL_STATUS_PARAM)

  // "Create a rule" opens the rule form itself, not just the section
  // that holds it: Monitors reads `?new=rule` on arrival.
  const goToNewRule = () =>
    setSearchParams(current => {
      const params = new URLSearchParams(current)
      params.set('section', 'monitors')
      params.set('new', 'rule')
      return params
    })

  return {
    searchParams,
    section,
    selectSection,
    deliveryFilters,
    deliveryOffset,
    setDeliveryFilters,
    setDeliveryOffset,
    inboxStatus,
    setInboxStatus,
    inboxFilters,
    setInboxFilters,
    clearAllInboxFilters,
    showAllInboxStatuses,
    goToNewRule,
  }
}
