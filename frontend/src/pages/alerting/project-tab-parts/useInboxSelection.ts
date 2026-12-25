import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type { AlertInboxGroup, AlertInboxListResponse } from '@/types'

import { createNoteDraftStore } from '../noteDraftStore'

export function useInboxSelection({
  inbox,
  pinnedIncident,
  focusIncidentId,
}: {
  inbox: Pick<AlertInboxListResponse, 'items'> | undefined
  pinnedIncident: AlertInboxGroup | null
  focusIncidentId?: string
}) {
  /** What is selected AND still on screen, as of the last render. See its write site. */
  const selectedIncidentIdsInViewRef = useRef<string[]>([])

  // Draft note per group. The backend has accepted a note on every inbox action
  // since the feature shipped, but nothing ever sent one — the field was
  // unreachable, so an operator had no way to record WHY they acked something.
  // Omitting the key leaves the stored note untouched.
  //
  // A store, not state: with a `Record` in this component, every
  // keystroke in any card re-rendered this 1,300-line page and every card on
  // it. The page still OWNS the drafts — they outlive a section switch, and the
  // mutation below reads them — but only the card being typed in re-renders.
  const [noteDraftStore] = useState(() => createNoteDraftStore())
  // An alert link names its incident, so the card it points at opens with its
  // deliveries already showing — the reader lands on the alert AND the actions
  // for it, instead of on a delivery whose incident is in another list further
  // up the page. Seeded once: collapsing it must stick.
  const [expandedIncidents, setExpandedIncidents] = useState<Set<string>>(
    () => new Set(focusIncidentId ? [focusIncidentId] : []),
  )
  const toggleIncident = useCallback((correlationGroupId: string) =>
    setExpandedIncidents(current => {
      const next = new Set(current)
      if (!next.delete(correlationGroupId)) next.add(correlationGroupId)
      return next
    }), [])

  // Which incidents the bulk bar will act on.
  //
  // An ARRAY and not a Set, because insertion order is meaningful all the way
  // to the wire: the endpoint answers with the rebuilt cards "in request order
  // after de-duplication", so the order a reader ticked the boxes in is the
  // order the response comes back in. It also lives here rather than inside
  // `AlertingInbox` for the same reason the note drafts and the expanded set do
  // — that component is conditionally rendered, so state inside it dies on a
  // section switch — plus one reason of its own: only this level holds the query
  // whose rows these ids point at, and pruning them is that query's business.
  const [selectedIncidentIds, setSelectedIncidentIds] = useState<string[]>([])
  // Everything an operator can currently SEE and therefore could have ticked:
  // the loaded pages, plus the pinned deep-linked card that sits outside them.
  const visibleIncidentIds = useMemo(() => {
    // No list, no cards: the pinned one is not drawn over a skeleton or an error.
    if (!inbox) return []
    const loaded = inbox.items.map(item => item.correlation_group_id)
    return pinnedIncident ? [pinnedIncident.correlation_group_id, ...loaded] : loaded
  }, [inbox, pinnedIncident])
  const visibleIncidentIdSet = useMemo(
    () => new Set(visibleIncidentIds),
    [visibleIncidentIds],
  )
  /*
   * A selected id that is no longer on screen is DROPPED, here, on the render
   * that stops showing it — never carried silently and never posted.
   *
   * The alternative was tempting and wrong. The ids stay valid server-side, so
   * a selection could survive a narrowing filter and be spent later; that is
   * precisely the failure to avoid, because the bar would then say "6 selected"
   * over a list showing two, and a bulk MUTE is not an action anyone should
   * take on incidents they cannot see. The events page keeps out-of-view ids on
   * purpose, but it does so in service of an explicit "Select all N matching"
   * affordance that names the number — this bar has no such control (see
   * `InboxBulkActionBar`), so an invisible selection here would have no way to
   * announce itself at all.
   *
   * Three things drop rows and all three are covered by pruning against what is
   * rendered, rather than by a handler on each: a status filter change (the
   * query key changes, so `inbox` goes undefined and the whole selection
   * clears), the 60s adaptive refetch or a colleague's action removing a row
   * from the filtered set, and leaving the Inbox section entirely (the query is
   * gated on `section`, so the selection does not outlive the tab that built
   * it).
   *
   * Adjusting state during render is React's documented way to react to a
   * change in derived data; the length guard makes it converge in one extra
   * render. An effect would let one paint through with a stale count on screen,
   * and — worse — would leave a window in which a click could post an id the
   * page had already decided to forget.
   */
  // The Set the cards read, rebuilt only when the selection changes — a fresh
  // Set per render was a fresh prop per render for every card. Built
  // from the raw list: an id it holds that is off screen has no card to read it.
  const selectedIncidentSet = useMemo(() => new Set(selectedIncidentIds), [selectedIncidentIds])
  const selectedIncidentIdsInView = selectedIncidentIds.filter(id =>
    visibleIncidentIdSet.has(id),
  )
  if (selectedIncidentIdsInView.length !== selectedIncidentIds.length) {
    setSelectedIncidentIds(selectedIncidentIdsInView)
  }
  // The same list, readable from inside an async handler that has already
  // awaited. `selectedIncidentIdsInView` is a render-scoped const, so a handler
  // that captured it before opening the mute confirmation still holds the list
  // as it was when the dialog opened — and the pruning above, which runs on
  // render, cannot reach that closure. A colleague resolving three of those rows
  // while the dialog sits open would otherwise have their work undone by the
  // confirm.
  //
  // Synced in an effect, not assigned during render: writing a ref while
  // rendering is what `react-hooks/refs` forbids, and an effect is soon enough
  // here by construction — the value is only ever read after an `await` that
  // spans at least one paint.
  useEffect(() => {
    selectedIncidentIdsInViewRef.current = selectedIncidentIdsInView
  })
  // Stable, like every callback the incident cards receive: they are memoized,
  // and a fresh function per render would re-render all of them anyway.
  const toggleIncidentSelected = useCallback((correlationGroupId: string, selected: boolean) =>
    setSelectedIncidentIds(current => {
      if (!selected) return current.filter(id => id !== correlationGroupId)
      // Idempotent on purpose: the checkbox is controlled, but a double event
      // must not be able to put one id in the list twice. The server drops
      // duplicates too — this keeps the COUNT the confirmation quotes honest,
      // which the server cannot do for us.
      return current.includes(correlationGroupId) ? current : [...current, correlationGroupId]
    }), [])
  // The batch form, for the header "select all N shown" box and the shift-click
  // range. One state update for the whole batch rather than a
  // toggle per id: the pruning pass above runs on every render, so fifty
  // sequential toggles would be fifty renders of a fifty-card list, and the bulk
  // bar's count would tick upward one incident at a time.
  //
  // It cannot widen the selection past what the caller passes, and the caller is
  // the Inbox section, which only ever passes ids it is currently rendering — so
  // the "nothing selected that is not on screen" contract above still holds by
  // construction and did not have to be relaxed for either control.
  const setIncidentsSelected = useCallback((correlationGroupIds: readonly string[], selected: boolean) =>
    setSelectedIncidentIds(current => {
      if (!selected) {
        const dropped = new Set(correlationGroupIds)
        const kept = current.filter(id => !dropped.has(id))
        return kept.length === current.length ? current : kept
      }
      const added = correlationGroupIds.filter(id => !current.includes(id))
      return added.length === 0 ? current : [...current, ...added]
    }), [])
  const clearIncidentSelection = () => setSelectedIncidentIds([])

  return {
    noteDraftStore,
    expandedIncidents,
    toggleIncident,
    selectedIncidentSet,
    selectedIncidentIdsInView,
    selectedIncidentIdsInViewRef,
    toggleIncidentSelected,
    setIncidentsSelected,
    clearIncidentSelection,
  }
}
