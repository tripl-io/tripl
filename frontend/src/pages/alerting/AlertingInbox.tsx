import { Fragment, useCallback, useMemo, useRef, useState } from 'react'
import { BellRing } from 'lucide-react'

import { EmptyState } from '@/components/empty-state'
import { DashedNote } from '@/components/primitives/dashed-note'
import { InlineAlert } from '@/components/primitives/inline-alert'
import { Panel } from '@/components/settings/kit'
import { ReadOnlyNotice, RefreshFailedNotice, SectionSkeleton, type RefreshableQuery } from '@/components/states'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { useProjectContacts } from '@/hooks/useProjectContacts'
import { alertInboxStatusLabel } from '@/lib/alertStatus'
import { formatDateTime } from '@/lib/datetime'
import { VIEWER_READ_ONLY_NOTICE, useCanWriteProject } from '@/lib/permissions'
import { getErrorMessage } from '@/lib/utils'
import type { AlertInboxGroup, AlertInboxListResponse } from '@/types'

import { FROM_MESSAGE_LINE, INBOX_CONSEQUENCES_LINE } from './inboxActionCopy'
import { liveInboxActionError, type InboxActionFailure } from './inboxActionErrors'
import { InboxFilterBar } from './InboxFilterBar'
import { EMPTY_INBOX_FILTERS, hasActiveInboxFilters, type InboxFilterState } from './inboxFilters'
import { LOOKBACK_LABEL, NO_SIBLINGS, coverageLabel, whoCanActLabel } from './inbox-parts/helpers'
import { IncidentCard } from './inbox-parts/IncidentCard'
import type { InboxActionVariables, InboxStatusFilter } from './inbox-parts/types'
import type { NoteDraftStore } from './noteDraftStore'

export type { InboxActionVariables, InboxStatusFilter } from './inbox-parts/types'

interface AlertingInboxProps {
  slug: string
  // Optional, not defaulted to an empty list: the empty state below has to tell
  // "not loaded yet" apart from "loaded and empty".
  inbox: AlertInboxListResponse | undefined
  // …and `isError` is the third fact. "No correlated alert groups" asserts the
  // reassuring one, and a failed request is the opposite fact about a queue
  // somebody is deciding whether to look at.
  isLoading: boolean
  isError: boolean
  loadError: unknown
  // The inbox query itself, for saying that a refresh of cards already on screen
  // failed; and whether "Show more" was the request that failed.
  refreshQuery?: RefreshableQuery
  loadMoreFailed?: boolean
  // The `?incident=` group, fetched by id and pinned, when it is NOT in the
  // pages loaded below. An alert's own deep link used to dead-end: it only
  // pre-expanded a card that was never fetched.
  pinnedGroup: AlertInboxGroup | null
  hasRules: boolean
  statusFilter: InboxStatusFilter
  onStatusFilterChange: (next: InboxStatusFilter) => void
  // Everything narrowing the list past its status. Owned by the page for the
  // same reason `statusFilter` is: it lives in the URL and it is part of the
  // query key, so this component may render it but must not hold it.
  filters: InboxFilterState
  onFiltersChange: (next: InboxFilterState) => void
  // "Show all" as ONE write. Both halves live in the URL, and react-router's
  // `setSearchParams` builds each call from the params of the last render — so
  // calling the status setter and then the filter setter in one click let the
  // second write restore the status the first had just cleared. Optional: when
  // absent, the two setters are called in turn.
  onClearAllFilters?: () => void
  // The empty state's "Show all": every status, filters off. Distinct from
  // Clear when the page opens on a status of its own — clearing back
  // to an empty Open queue would show nothing new. Falls back to Clear.
  onShowAll?: () => void
  // The status the page opens on; the filter bar does not count it as a
  // filter the reader set. '' (All) when absent.
  defaultStatusFilter?: InboxStatusFilter
  onLoadMore: () => void
  hasMore: boolean
  isLoadingMore: boolean
  // Draft notes and expansion both outlive a section switch, so they are owned
  // by the page, not by this conditionally-rendered component. The drafts are
  // a store rather than state, so a keystroke re-renders the one card being
  // typed in instead of the page and every card on it.
  noteDraftStore: NoteDraftStore
  expandedIncidents: ReadonlySet<string>
  toggleIncident: (correlationGroupId: string) => void
  // …and so is the bulk selection, threaded in exactly the way those two are.
  // It lives on the page and not here for a reason this component
  // cannot serve: the page owns the query whose rows these ids index into, so it
  // is the only thing that can prune a selection when a status filter changes or
  // a refetch drops rows. It also owns the floating bulk bar, which is fixed to
  // the viewport rather than to this list.
  //
  // These are always passed as a matched pair with the bar; a card renders its
  // checkbox from the same `canWrite` gate that decides its action row, so a
  // viewer cannot build a selection they would not be allowed to act on.
  selectedIncidents: ReadonlySet<string>
  toggleIncidentSelected: (correlationGroupId: string, selected: boolean) => void
  // Set several at once, for the header "select all shown" box and the
  // shift-click range. Separate from the single toggle rather than
  // folded into it because the page has to add or drop the whole batch in ONE
  // state update: fifty sequential toggles would each re-run the pruning pass
  // below them, and the bulk bar would count up one incident at a time.
  setIncidentsSelected: (correlationGroupIds: readonly string[], selected: boolean) => void
  onAction: (variables: InboxActionVariables) => void
  // The rows an action is in flight for. A single shared `isActionPending`
  // disabled all ~80 buttons on the page, so triage was strictly serial and the
  // row you touched showed nothing at all. A SET, not one id:
  // with one id, acting on B while A was in flight re-enabled A's buttons and
  // pinned any failure of A on B.
  pendingGroupIds: ReadonlySet<string>
  // …and each row's own failure. The error used to render once, below every
  // card, ~3,000px from the row it was about. Each failure carries the card
  // state it failed against, and shows only while the live card still matches
  // it — a colleague's resolve or a bulk action retires it.
  actionErrors: ReadonlyMap<string, InboxActionFailure>
  // Where a reader with no rules is sent. Rules moved off the destination cards
  // into their own section, so this points at Monitors — adding a
  // channel is not what unblocks an empty inbox, adding a rule is.
  onGoToMonitors: () => void
  focusDeliveryId?: string
  focusItemKey?: string
  // The incident a link named (`?incident=`): an alert message's, the bell's
  // or an event's alerts link. Its card gets one line above it.
  focusIncidentId?: string
}

/**
 * The Inbox section of the alerting page: correlated incident groups and the
 * actions that close them.
 */
export function AlertingInbox({
  slug,
  inbox,
  isLoading,
  isError,
  loadError,
  refreshQuery,
  loadMoreFailed = false,
  pinnedGroup,
  hasRules,
  statusFilter,
  onStatusFilterChange,
  filters,
  onFiltersChange,
  onClearAllFilters,
  onShowAll,
  defaultStatusFilter = '',
  onLoadMore,
  hasMore,
  isLoadingMore,
  noteDraftStore,
  expandedIncidents,
  toggleIncident,
  selectedIncidents,
  toggleIncidentSelected,
  setIncidentsSelected,
  onAction,
  pendingGroupIds,
  actionErrors,
  onGoToMonitors,
  focusDeliveryId,
  focusItemKey,
  focusIncidentId,
}: AlertingInboxProps) {
  const items = inbox?.items ?? []
  // A failed poll or "Show more" keeps the loaded pages, and the cards stay.
  const loadFailed = isError && inbox === undefined
  const total = inbox?.total ?? 0
  // Every inbox action is editor-only server-side (deps.py `require_editor`),
  // and this page used to render all five buttons on all fifty rows to a viewer
  // whose every click came back 403. Read once for the section;
  // the cards below omit their action cluster entirely rather than showing 250
  // disabled buttons with no explanation attached to any of them.
  const canWrite = useCanWriteProject()
  // A viewer is told who CAN act, by name: the read-only notice alone said
  // "an editor or owner", and a reader who came from Slack does not know who
  // that is. Read only for a viewer, off the roster and the project's members.
  const contacts = useProjectContacts(slug, { enabled: !canWrite })
  const whoCanAct = canWrite ? '' : whoCanActLabel(contacts.owners, contacts.editors)

  // Which OTHER loaded incidents share a scope. Two groups on the same scope
  // are the same event seen through different detectors, and muting one leaves
  // the other paging — the card has to say so, or "I muted it and it came back"
  // is the only available reading.
  const siblingsByGroupId = useMemo(() => {
    const byScope = new Map<string, AlertInboxGroup[]>()
    const loaded = inbox?.items ?? []
    const rendered = pinnedGroup ? [pinnedGroup, ...loaded] : loaded
    for (const group of rendered) {
      const bucket = byScope.get(group.scope_ref)
      if (bucket) bucket.push(group)
      else byScope.set(group.scope_ref, [group])
    }
    const out = new Map<string, AlertInboxGroup[]>()
    for (const group of rendered) {
      const others = (byScope.get(group.scope_ref) ?? []).filter(
        other => other.correlation_group_id !== group.correlation_group_id,
      )
      if (others.length > 0) out.set(group.correlation_group_id, others)
    }
    return out
  }, [inbox, pinnedGroup])

  // Every card on screen, in render order: the pinned deep-linked one first (it
  // sits above the list), then the loaded pages. This is both what "select all
  // N shown" covers and the axis a shift-click range walks, and it is the ONLY
  // set either may touch — it is exactly the set `ProjectAlertingTab`'s pruning
  // contract guarantees, so neither control can leave a selected id off screen.
  const selectableIds = useMemo(() => {
    // Empty in the loading and error branches, because the body renders zero
    // cards in both: a header control over an empty panel would select
    // incidents nobody can see.
    if (isLoading || loadFailed) return []
    const loaded = (inbox?.items ?? []).map(group => group.correlation_group_id)
    return pinnedGroup ? [pinnedGroup.correlation_group_id, ...loaded] : loaded
  }, [inbox, pinnedGroup, isLoading, loadFailed])
  const selectedShownCount = selectableIds.filter(id => selectedIncidents.has(id)).length
  // One string for the visible text and the accessible name (label-in-name).
  const selectAllLabel = pinnedGroup
    ? `Select all ${selectableIds.length} shown (${items.length} in the list + 1 opened by link)`
    : `Select all ${selectableIds.length} shown`
  const allShownSelected =
    selectableIds.length > 0 && selectedShownCount === selectableIds.length

  // The last checkbox the operator touched, as the anchor a shift-click extends
  // from. A ref and not state: it changes nothing on screen by itself, and
  // re-rendering fifty cards to remember where the last click was would be a
  // render per tick of a sweep.
  const rangeAnchorId = useRef<string | null>(null)

  /**
   * One card's checkbox, with shift extending the range from the last one
   * touched — so clearing a page of 50 is two clicks rather than 50.
   *
   * The whole range takes the state the CLICKED box just moved to, which is what
   * every list with this gesture does: shift-click a ticked box to clear the run,
   * an unticked one to fill it. Both ends are on screen and both were chosen by
   * the operator, so this creates no selection they cannot see — the property
   * `InboxBulkActionBar` refuses "select all N matching" to protect.
   */
  // Stable across renders that do not change the list, so the memoized cards
  // below are not all re-rendered by one of them changing.
  const selectIncident = useCallback((
    correlationGroupId: string,
    selected: boolean,
    extendRange: boolean,
  ) => {
    const anchorIndex = rangeAnchorId.current
      ? selectableIds.indexOf(rangeAnchorId.current)
      : -1
    const clickedIndex = selectableIds.indexOf(correlationGroupId)
    rangeAnchorId.current = correlationGroupId
    // No anchor yet, or an anchor whose row has since been pruned: fall back to
    // the plain single toggle rather than guessing at a range.
    if (!extendRange || anchorIndex < 0 || clickedIndex < 0 || anchorIndex === clickedIndex) {
      toggleIncidentSelected(correlationGroupId, selected)
      return
    }
    const start = Math.min(anchorIndex, clickedIndex)
    const end = Math.max(anchorIndex, clickedIndex)
    setIncidentsSelected(selectableIds.slice(start, end + 1), selected)
  }, [selectableIds, toggleIncidentSelected, setIncidentsSelected])

  // Bumped by "Show all", which clears the filters from OUTSIDE the bar: a
  // scope typed inside the debounce window lives only in the bar's own draft,
  // and remounting is the one reset that also drops the pending debounce —
  // otherwise it fired afterwards and re-applied what was just cleared.
  const [filterBarGeneration, setFilterBarGeneration] = useState(0)
  // Status and every other filter off, in one write when the page offers one.
  const clearAllFilters = () => {
    if (onClearAllFilters) {
      onClearAllFilters()
    } else {
      onStatusFilterChange('')
      onFiltersChange(EMPTY_INBOX_FILTERS)
    }
  }

  const windowTruncatedAt = inbox?.window_truncated_at ?? null
  const subtitle = isLoading
    ? 'Loading…'
    : loadFailed
      ? 'Could not load'
      : `Showing ${items.length} of ${total}${pinnedGroup ? ' + 1 opened by link' : ''} · ${coverageLabel(windowTruncatedAt)}`

  const errorMessageFor = (group: AlertInboxGroup) => {
    const failure = liveInboxActionError(actionErrors, group)
    return failure ? getErrorMessage(failure.error) : null
  }

  const renderCard = (group: AlertInboxGroup, isPinned: boolean) => {
    const card = (
      <IncidentCard
        key={group.correlation_group_id}
        slug={slug}
        group={group}
        isPinned={isPinned}
        siblings={siblingsByGroupId.get(group.correlation_group_id) ?? NO_SIBLINGS}
        noteDraftStore={noteDraftStore}
        isExpanded={expandedIncidents.has(group.correlation_group_id)}
        toggleIncident={toggleIncident}
        isSelected={selectedIncidents.has(group.correlation_group_id)}
        onSelectChange={selectIncident}
        onAction={onAction}
        canWrite={canWrite}
        isPending={pendingGroupIds.has(group.correlation_group_id)}
        errorMessage={errorMessageFor(group)}
        focusDeliveryId={focusDeliveryId}
        focusItemKey={focusItemKey}
        isLinkTarget={!!focusIncidentId && group.correlation_group_id === focusIncidentId}
      />
    )
    if (!focusIncidentId || group.correlation_group_id !== focusIncidentId) return card
    // Once, above the card the link named: what this page calls the thing a
    // message called an alert, and what to do with it.
    return (
      <Fragment key={group.correlation_group_id}>
        <div className="mb-1 text-body-sm text-fg-secondary" data-testid="incident-from-message">
          <p>{FROM_MESSAGE_LINE}</p>
          {canWrite && <p>{INBOX_CONSEQUENCES_LINE}</p>}
        </div>
        {card}
      </Fragment>
    )
  }

  return (
    <div className="min-w-0 space-y-4">
      {/* Once, at the head of the section — not on each of the cards, which is
          the same sentence up to fifty times for one fact about the account. */}
      {!canWrite && (
        <ReadOnlyNotice>
          {VIEWER_READ_ONLY_NOTICE}
          {whoCanAct && ` ${whoCanAct}`}
        </ReadOnlyNotice>
      )}
      {/* Without a rule nothing can correlate, so an empty list here would
          read as "no incidents" when the truth is "nothing can produce
          one". Say which, and where to fix it. */}
      {/* "0 incidents", the word the rest of the UI uses — not "0 groups",
          an internal term. The CTA is a button, not an underlined word
          mid-sentence; viewers get the sentence without it, since a rule is
          an editor write. */}
      {!hasRules && (
        <Panel title={<span className="sr-only">Inbox</span>}>
          <EmptyState
            size="sm"
            headingLevel={3}
            icon={BellRing}
            title="No alert rules yet"
            description="Nothing can raise an incident until a rule watches a scan. When a rule fires, its incidents show up here."
            action={
              canWrite ? (
                <Button size="sm" onClick={onGoToMonitors}>
                  New rule
                </Button>
              ) : undefined
            }
          />
        </Panel>
      )}
      {hasRules && (
        // The heading stays for heading navigation but is not drawn: the tab
        // above it is already called Inbox.
        <Panel
          title={<span className="sr-only">Inbox</span>}
          // Select-all sits beside the count it refers to, not at the far edge of
          // a 1000px header where it read as a stranger to the list.
          subtitle={
            <span className="inline-flex flex-wrap items-center gap-x-4 gap-y-1">
              <span>{subtitle}</span>
              {/* "Select all N shown", not "select all N matching" — the number in
                  the label is the number of cards under it, so what the bulk bar
                  is about to act on is on screen and countable. That is the line
                  `InboxBulkActionBar` draws: what it refuses is a one-click sweep
                  of rows nobody has seen, not a sweep of the page in front of
                  you, which today costs 50 ticks on 16px boxes. */}
              {canWrite && selectableIds.length > 0 && (
                <span className="flex items-center gap-1.5">
                  <Checkbox
                    checked={allShownSelected ? true : selectedShownCount > 0 ? 'indeterminate' : false}
                    onCheckedChange={checked => setIncidentsSelected(selectableIds, checked === true)}
                    aria-label={pinnedGroup ? selectAllLabel : `${selectAllLabel} incidents`}
                    title="Shift-click two incident checkboxes to select everything between them."
                  />
                  {/* May wrap: with the link suffix it is ~55 characters, wider than a phone. */}
                  <span className="text-body-sm text-fg-secondary">{selectAllLabel}</span>
                </span>
              )}
            </span>
          }
        >
          <div className="space-y-3 p-4">
            {/* Above the truncation notice and the list alike: the controls that
                decide what is below them must not move as the answer changes, and
                a reader who filtered into an empty result needs the control that
                did it on screen, not scrolled past. */}
            <InboxFilterBar
              key={filterBarGeneration}
              value={filters}
              onChange={onFiltersChange}
              status={statusFilter}
              onStatusChange={onStatusFilterChange}
              statusCounts={inbox?.status_counts}
              defaultStatus={defaultStatusFilter}
              onClearAll={clearAllFilters}
            />
            {/* ABOVE the loading/error/empty/list ternary, not inside its last
                branch. The cap drops rows before grouping and before the status
                filter, so a filter whose matching incidents were the dropped ones
                renders ZERO cards — and that reader is the one who most needs to
                know the window was cut, because a bare "No resolved incidents."
                reads as an answer about the project rather than about the page.

                Safe in every branch: `window_truncated_at` comes off the response,
                so it is null while loading and null on an error, and this renders
                nothing in both. */}
            {windowTruncatedAt && (
              <DashedNote>
                <p role="status">
                  This project sent more alerts in the {LOOKBACK_LABEL} than the Inbox reads at
                  once, so the list starts at {formatDateTime(windowTruncatedAt)}. An incident
                  whose last delivery was before then is not here unless it is still silenced —
                  it has not been resolved, and its own link still opens it.
                </p>
              </DashedNote>
            )}
            {refreshQuery && <RefreshFailedNotice queries={[refreshQuery]} what="the inbox" />}
            {isLoading ? (
              // Card-shaped, not a sentence in a dashed box (#237).
              <SectionSkeleton variant="list" rows={3} label="Loading incidents…" />
            ) : loadFailed ? (
              <InlineAlert tone="error">
                Could not load the inbox: {getErrorMessage(loadError)}
              </InlineAlert>
            ) : items.length === 0 && !pinnedGroup ? (
              <DashedNote size="lg" className="text-fg-tertiary">
                {statusFilter || hasActiveInboxFilters(filters) ? (
                  <>
                    {/* Naming the filter is the difference between "nothing has
                        ever happened here" and "nothing matches what you asked
                        for" — and the second one is undoable. */}
                    {/* The window is deliberately NOT named here any more.
                        A silenced incident is now held past it, so
                        "no muted incidents in the last 30 days" would state a
                        bound that does not govern the very filter it describes —
                        and ?status=muted is precisely the filter the rescue
                        serves. The filter's own name still does the work this
                        sentence exists for. */}
                    {/* Both halves are named because either can be the one that
                        emptied the page, and a sentence that mentions only the
                        status sends a reader to clear a filter that was not the
                        cause. */}
                    No {statusFilter ? `${alertInboxStatusLabel(statusFilter).toLowerCase()} ` : ''}
                    incidents
                    {hasActiveInboxFilters(filters) ? ' match these filters' : ''}.{' '}
                    <button
                      type="button"
                      onClick={() => {
                        if (onShowAll) onShowAll()
                        else clearAllFilters()
                        setFilterBarGeneration(generation => generation + 1)
                      }}
                      className="underline underline-offset-2"
                    >
                      Show all
                    </button>
                  </>
                ) : (
                  // "Incidents", as the rest of the UI calls them — not
                  // "correlated alert groups".
                  `No incidents in the ${LOOKBACK_LABEL}. When a rule fires, it shows up here.`
                )}
              </DashedNote>
            ) : (
              <>
                {/* No second "Of the N loaded: x open" line: the header says how
                    many are shown, and the Status filter carries the per-status
                    counts, so a third count over a third population only
                    disagreed with them. */}
                {pinnedGroup && (
                  <div className="space-y-1">
                    <p className="text-body-sm text-fg-tertiary">
                      Opened by link, outside the list below. Select all and bulk actions include it.
                    </p>
                    {renderCard(pinnedGroup, true)}
                  </div>
                )}
                <div className="space-y-2">{items.map(group => renderCard(group, false))}</div>
                {hasMore && (
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      className="max-sm:h-9"
                      disabled={isLoadingMore}
                      onClick={onLoadMore}
                    >
                      {isLoadingMore ? 'Loading…' : `Show more (${total - items.length} left)`}
                    </Button>
                    {loadMoreFailed && !isLoadingMore && (
                      <>
                        <span role="alert" className="text-body-sm text-destructive">
                          Could not load more incidents: {getErrorMessage(loadError)}
                        </span>
                        <Button variant="ghost" size="sm" className="max-sm:h-9" onClick={onLoadMore}>
                          Retry
                        </Button>
                      </>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        </Panel>
      )}
    </div>
  )
}
