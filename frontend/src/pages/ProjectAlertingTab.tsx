import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { alertingApi } from '@/api/alerting'
import { ErrorState } from '@/components/error-state'
import { CountBadge } from '@/components/primitives/count-badge'
import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useConfirm } from '@/hooks/useConfirm'
import { SILENT_ERROR_META, surfaceError } from '@/lib/errorFeedback'
import { formatCompactNumber } from '@/lib/format'
import { useCanWriteProject } from '@/lib/permissions'
import type { AlertDestination } from '@/types'

import { invalidateAlertingConfig } from './alerting/alertingCache'
import { AlertingGuidedSetup } from './alerting/AlertingGuidedSetup'
import { CHANNEL_META } from './alerting/channelMeta'
import type { DestinationChannel } from './alerting/constants'
import { describeDeletionImpact } from './alerting/deletionImpact'
import { DestinationDialog, type DestinationDialogTarget } from './alerting/DestinationDialog'
import { FAILED_WINDOW_DAYS } from './alerting/deliveryFilters'
import { INBOX_DEFAULT_STATUS } from './alerting/inboxFilters'
import {
  ALERTING_SECTIONS,
  AlertAuditPanel,
  AlertingInbox,
  DELIVERY_PAGE_SIZE,
  DestinationsSection,
  InboxBulkActionBar,
  MonitorsSection,
  SECTION_COUNT_WORD,
  SECTION_LABELS,
  SECTION_PREFETCH,
  type AlertingSection,
} from './alerting/project-tab-parts/sections'
import { SectionFallback, SectionSuspense } from './alerting/project-tab-parts/SectionSuspense'
import { useAlertingQueries } from './alerting/project-tab-parts/useAlertingQueries'
import { useAlertingUrlState } from './alerting/project-tab-parts/useAlertingUrlState'
import { useInboxActions } from './alerting/project-tab-parts/useInboxActions'
import { useInboxSelection } from './alerting/project-tab-parts/useInboxSelection'
import { useAlertingTabCounts } from './alerting/useAlertingTabCounts'
import { usePendingIds } from './alerting/usePendingIds'

export default function ProjectAlertingTab({ slug, focusDeliveryId, focusItemKey, focusScanId, focusIncidentId }: { slug: string; focusDeliveryId?: string; focusItemKey?: string; focusScanId?: string; focusIncidentId?: string }) {
  const qc = useQueryClient()
  const { confirm, dialog } = useConfirm()
  // Every mutation on this page is editor-only (deps.py `require_editor`), and
  // the sections below each hide their own write controls and say why once.
  // The page reads the role for the one write path that is not a button of its
  // own: this dialog, which can outlive the control that opened it.
  const canWrite = useCanWriteProject()
  // What the destination dialog is open for, or null while it is closed. The
  // form itself lives in DestinationDialog, keyed per opening.
  const [destinationDialog, setDestinationDialog] = useState<DestinationDialogTarget | null>(null)
  // Bumped on every opening, so reopening the same channel mounts a fresh
  // form and fresh mutations rather than the previous attempt.
  const [destinationDialogOpenings, setDestinationDialogOpenings] = useState(0)
  // Which destination card should open its rule form by itself — the guided
  // checklist's step 3, handed to the card that owns the destination just
  // created. Cleared the moment the card consumes it, so it cannot re-open the
  // dialog the reader has just closed.
  const [autoOpenRuleForDestinationId, setAutoOpenRuleForDestinationId] =
    useState<string | null>(null)
  const [autoOpenRuleDestinationName, setAutoOpenRuleDestinationName] =
    useState<string | null>(null)

  const {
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
  } = useAlertingUrlState({ focusDeliveryId, focusScanId, focusIncidentId })

  const {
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
  } = useAlertingQueries({
    slug,
    section,
    focusDeliveryId,
    focusIncidentId,
    deliveryFilters,
    deliveryOffset,
    inboxStatus,
    inboxFilters,
    searchParams,
  })

  const allRules = destinations.flatMap(destination =>
    destination.rules.map(rule => ({
      ...rule,
      destination_name: destination.name,
      destination_id: destination.id,
    })))

  // Create and update live in DestinationDialog and render their errors there.
  // Delete has no dialog of its own to report in, so it says why in a toast
  // rather than doing nothing visible.
  const deletingDestinations = usePendingIds()
  const deleteDestinationMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (destinationId: string) => alertingApi.deleteDestination(slug, destinationId),
    onMutate: deletingDestinations.start,
    onSettled: (_data, _error, destinationId) => deletingDestinations.finish(destinationId),
    onSuccess: () => invalidateAlertingConfig(qc, slug),
    onError: error => {
      surfaceError(error)
    },
  })

  const openDestinationDialog = (target: DestinationDialogTarget) => {
    setDestinationDialog(target)
    setDestinationDialogOpenings(count => count + 1)
  }
  const closeDestinationDialog = () => setDestinationDialog(null)

  const handleDestinationCreated = (created: AlertDestination, handOffToRule: boolean) => {
    setDestinationDialog(null)
    if (!handOffToRule) {
      // Adding one more channel is not a setup flow: stay on the list it was
      // added to, and say it worked.
      toast.success(`Destination "${created.name}" created`)
      return
    }
    // Step 2 of the checklist has to land on step 3. It used to land nowhere:
    // creating the destination flipped `hasDestinations`, which took
    // `showGuidedSetup` false, which dropped the reader on the default Inbox
    // section reading "No rules yet, so nothing can raise an incident" — with
    // the destination they just made on a tab they were not on. The checklist
    // promises "a rule prefilled on the new destination", so open exactly that.
    // The section named here is the one that owns the rule
    // form, which is Monitors now — landing on Destinations would
    // reproduce the original bug with a different tab.
    selectSection('monitors')
    setAutoOpenRuleForDestinationId(created.id)
    setAutoOpenRuleDestinationName(created.name)
    // The hand-off used to happen without a word that step 2 worked.
    toast.success(`Destination "${created.name}" created — now choose what should alert`)
  }

  const handleDeleteDestination = async (destination: AlertDestination) => {
    const ok = await confirm({
      title: 'Delete destination',
      // This dialog is the control that actually gates the cascade, and it named
      // none of it: `Delete "TG" and all its alert rules?` over a delete that
      // also takes every delivery, every incident group built from them, and the
      // notes and mutes an operator typed on those incidents. The only place
      // stating the numbers was a `title` on the button behind it — invisible on
      // touch, and invisible once this dialog is open.
      message: `Delete "${destination.name}" and all its alert rules? `
        + describeDeletionImpact(destination.delivery_count, destination.incident_count),
      confirmLabel: 'Delete',
      variant: 'danger',
    })
    // Never a second DELETE for a row that is already going; another row's
    // delete in flight does not hold this one back.
    if (ok && !deletingDestinations.isInFlight(destination.id)) deleteDestinationMut.mutate(destination.id)
  }

  const {
    noteDraftStore,
    expandedIncidents,
    toggleIncident,
    selectedIncidentSet,
    selectedIncidentIdsInView,
    selectedIncidentIdsInViewRef,
    toggleIncidentSelected,
    setIncidentsSelected,
    clearIncidentSelection,
  } = useInboxSelection({ inbox, pinnedIncident, focusIncidentId })

  const {
    pendingActionGroupIds,
    actionErrors,
    onInboxAction,
    handleInboxBulkAction,
    isBulkPending,
  } = useInboxActions({
    slug,
    inboxKey,
    noteDraftStore,
    selectedIncidentIdsInView,
    selectedIncidentIdsInViewRef,
    clearIncidentSelection,
    confirm,
  })

  const hasDestinations = destinations.length > 0
  const hasRules = allRules.length > 0
  // Delivery history means alerts have fired before, so the project is NOT a
  // blank slate even if its destinations/rules were later removed — keep the
  // normal view (with the Audit log) rather than collapsing to guided setup.
  const hasDeliveries = (everDelivered?.total ?? 0) > 0
  // Before anything is configured, collapse the empty boxes (monitors,
  // destinations, inbox) into one guided flow. The Inbox card also stays
  // hidden until a rule exists, so it never shows an empty group before the
  // first rule can produce one.
  //
  // Gated on both probes having ANSWERED, not on their defaults being empty:
  // `destinations` defaults to `[]` and the delivery probe starts undefined, so
  // this was true on first paint — a configured project was told it had nothing
  // set up, with the whole tab strip hidden, on every load. A sub-second flash
  // normally; permanent whenever both requests fail, which is exactly when the
  // page has the least business asserting anything.
  const showGuidedSetup =
    destinationsLoaded
    && deliveryProbeAnswered
    && !hasDestinations
    && !hasRules
    && !hasDeliveries
  // "Inbox 3" and "Delivery log 2" on the strip. Only while the strip
  // is shown, and on the inbox's own cadence.
  const tabCounts = useAlertingTabCounts(slug, {
    enabled: !showGuidedSetup,
    refetchInterval: inboxRefetchInterval,
  })
  const sectionCount: Partial<Record<AlertingSection, number | undefined>> = {
    inbox: tabCounts.openIncidents,
    audit: tabCounts.failedDeliveries,
  }
  // A demo project is zero-egress: the API accepts no destination but the local
  // demo sink, so offering the channel buttons would only walk the user into a
  // rejection. Say why instead.
  const isDemo = project?.is_demo === true

  // Every channel button outside guided setup. Adding a channel hands on to a
  // rule form only while the project has no rule at all — otherwise the
  // reader is adding one more channel and stays on the list.
  const openCreate = (type: DestinationChannel) =>
    openDestinationDialog({ mode: 'create', type, handOffToRule: !hasRules })

  // Monitors and Destinations are both drawn FROM the destinations list, so
  // while it is missing they have nothing true to say: a failed load used to
  // render "No alert destinations" and "No rules yet … Add a destination",
  // inviting a duplicate setup on a transient 500.
  const destinationsUnavailable = destinationsQuery.isError && !destinationsLoaded ? (
    <ErrorState
      title="Could not load alert destinations"
      error={destinationsQuery.error}
      onRetry={() => void destinationsQuery.refetch()}
    />
  ) : destinationsQuery.isPending ? (
    // The section's own shape while its data is on the way.
    <SectionFallback section={section} />
  ) : null
  // A refresh that failed while a list is on screen keeps the list (and any
  // editor open over it) and says so in one line, instead of replacing it.
  const destinationsRefreshFailed = destinationsQuery.isError && destinationsLoaded ? (
    <p role="status" className="flex flex-wrap items-center gap-2 text-body-sm text-fg-tertiary">
      Could not refresh alert destinations; showing the last loaded list.
      <button
        type="button"
        className="underline underline-offset-2"
        onClick={() => void destinationsQuery.refetch()}
      >
        Retry
      </button>
    </p>
  ) : null

  return (
    <PageContainer>
      {dialog}
      <PageHeader
        title="Alerts"
        // A demo can only reach the local sink, so promising Slack/Telegram
        // delivery at the top of the page sells something this project cannot
        // do — the honest note used to appear only below the destination cards.
        description={
          isDemo
            ? 'Route active anomaly signals through rules and destinations. In a demo project every destination is a local sink: deliveries are recorded and rendered here, and none of them leave this instance.'
            // All six channels, not the three the page shipped with: the
            // issue-tracker integrations went unnoticed from here.
            : 'Route active anomaly signals to Slack, Telegram, email, webhooks, Jira, Linear, PagerDuty or Microsoft Teams. Rules are project-level and apply to every scan in the project.'
        }
      />

      {/* No tab strip while nothing is configured: with no destinations, no
          rules and no deliveries, every section but the checklist is empty by
          construction, and offering them is four doors onto one room. */}
      <Tabs
        value={section}
        onValueChange={next => selectSection(next as AlertingSection)}
        className="gap-6"
      >
      {!showGuidedSetup && (
        // `ui/Tabs`: Radix brings the roving tabIndex, the wrapping
        // arrow keys, Home/End and the tab/tabpanel ids the hand-rolled strip
        // reimplemented. Selection follows focus and still
        // pushes `?section=`, so Back returns to the previous section.
        // Tighter on a phone: at 390px the default padding pushed the last
        // tab's count badge past the edge ("4 fa").
        <TabsList aria-label="Alerting sections" className="max-sm:gap-0">
          {ALERTING_SECTIONS.map(value => {
            // Zero says nothing a bare label does not, so it is left off:
            // only open incidents and failed deliveries earn the red count.
            const count = sectionCount[value] || undefined
            const countWord = SECTION_COUNT_WORD[value]
            return (
              <TabsTrigger
                key={value}
                value={value}
                // Only the selected tab points at a panel: exactly one section is
                // mounted at a time, and an aria-controls naming an id that is not
                // in the document is a broken reference, not a hint.
                {...(section === value ? {} : { 'aria-controls': undefined })}
                onPointerEnter={() => void SECTION_PREFETCH[value]().catch(() => {})}
                onFocus={() => void SECTION_PREFETCH[value]().catch(() => {})}
                count={countWord ? undefined : count}
                countUrgent
                className="max-sm:px-2"
              >
                {SECTION_LABELS[value]}
                {/* The trigger's own count is a bare number, so a worded one is
                    drawn here, in the same red pill and with the same
                    out-of-pill name the trigger gives its number. */}
                {countWord && count !== undefined && (
                  <>
                    <span aria-hidden="true" title={`${count} ${countWord} in the last ${FAILED_WINDOW_DAYS} days`}>
                      <CountBadge count={`${formatCompactNumber(count)} ${countWord}`} urgent />
                    </span>
                    {' '}
                    <span className="sr-only">{`(${count} ${countWord} in the last ${FAILED_WINDOW_DAYS} days)`}</span>
                  </>
                )}
              </TabsTrigger>
            )
          })}
        </TabsList>
      )}

      {showGuidedSetup ? (
        <>
          {/* No empty "Delivery log" panel under the setup any more:
              guided state requires zero deliveries, so it could only ever say
              "No deliveries yet" — the tab strip brings it back with the first
              destination. */}
          <AlertingGuidedSetup
            slug={slug}
            channels={CHANNEL_META}
            // Unknown until the project answers: no step 0 rather than a
            // wrong one.
            hasScans={(project?.summary?.scan_count ?? 1) > 0}
            onPickChannel={type => openDestinationDialog({ mode: 'create', type, handOffToRule: true })}
          />
        </>
      ) : (
      <>
      {/* Each section body is the PANEL of the tab above it. `space-y-6` moves
          onto the wrapper because these children used to be direct children of
          the page's own stack. */}
      {section === 'monitors' && (
        <TabsContent value="monitors" className="space-y-6">
        <SectionSuspense section="monitors">
        {destinationsRefreshFailed}
        {destinationsUnavailable ?? (
        <MonitorsSection
          slug={slug}
          destinations={destinations}
          rules={allRules}
          eventTypes={eventTypes}
          scans={scans}
          scansLoaded={scansLoaded}
          scansFailed={scansFailed}
          canWrite={canWrite}
          autoOpenRuleForDestinationId={autoOpenRuleForDestinationId}
          autoOpenRuleDestinationName={autoOpenRuleDestinationName}
          onAutoOpenRuleConsumed={() => {
            setAutoOpenRuleForDestinationId(null)
            setAutoOpenRuleDestinationName(null)
          }}
          onGoToDestinations={() => selectSection('destinations')}
        />
        )}
        </SectionSuspense>
        </TabsContent>
      )}

      {section === 'destinations' && (
        <TabsContent value="destinations" className="space-y-6">
        <SectionSuspense section="destinations">
        {destinationsRefreshFailed}
        {destinationsUnavailable ?? (
        <DestinationsSection
          slug={slug}
          destinations={destinations}
          isDemo={isDemo}
          onCreateDestination={openCreate}
          onEditDestination={destination => openDestinationDialog({ mode: 'edit', destination })}
          onDeleteDestination={handleDeleteDestination}
          deletingDestinationIds={deletingDestinations.pending}
        />
        )}
        </SectionSuspense>
        </TabsContent>
      )}

      {section === 'inbox' && (
        <TabsContent value="inbox" className="space-y-6">
        <SectionSuspense section="inbox">
        {/* The Inbox does not need the destinations list to show incidents,
            but its "No rules yet" gate reads it — so while it is missing the
            gate asserts nothing (below) and the failure is said here rather
            than silently. */}
        {destinationsRefreshFailed}
        {destinationsQuery.isError && !destinationsLoaded && (
          <p role="status" className="flex flex-wrap items-center gap-2 text-body-sm text-fg-tertiary">
            Could not load alert destinations and rules; the incidents below are unaffected.
            <button
              type="button"
              className="underline underline-offset-2"
              onClick={() => void destinationsQuery.refetch()}
            >
              Retry
            </button>
          </p>
        )}
        <AlertingInbox
          slug={slug}
          inbox={inbox}
          isLoading={inboxQuery.isLoading}
          isError={inboxQuery.isError}
          loadError={inboxQuery.error}
          refreshQuery={inboxQuery}
          loadMoreFailed={inboxQuery.isFetchNextPageError}
          pinnedGroup={pinnedIncident}
          // "No rules yet" is a claim, and a destinations list that failed or
          // has not answered cannot back it: unknown reads as "has rules",
          // the state that asserts nothing.
          hasRules={hasRules || !destinationsLoaded}
          statusFilter={inboxStatus}
          onStatusFilterChange={setInboxStatus}
          filters={inboxFilters}
          onFiltersChange={setInboxFilters}
          onClearAllFilters={clearAllInboxFilters}
          onShowAll={showAllInboxStatuses}
          defaultStatusFilter={INBOX_DEFAULT_STATUS}
          onLoadMore={() => void inboxQuery.fetchNextPage()}
          hasMore={inboxQuery.hasNextPage}
          isLoadingMore={inboxQuery.isFetchingNextPage}
          noteDraftStore={noteDraftStore}
          expandedIncidents={expandedIncidents}
          toggleIncident={toggleIncident}
          selectedIncidents={selectedIncidentSet}
          toggleIncidentSelected={toggleIncidentSelected}
          setIncidentsSelected={setIncidentsSelected}
          onAction={onInboxAction}
          pendingGroupIds={pendingActionGroupIds}
          actionErrors={actionErrors}
          onGoToMonitors={goToNewRule}
          focusDeliveryId={focusDeliveryId}
          focusItemKey={focusItemKey}
          focusIncidentId={focusIncidentId}
        />
        {/* Fixed to the viewport, so its position in the DOM is free — and it
            belongs INSIDE the Inbox panel, because a bulk bar reachable from
            the Delivery log would be a control acting on rows that tab does not
            show. It renders nothing at zero selection, so this costs an empty
            component on every other visit to the section.

            Gated on `canWrite` as well as on the selection being non-empty: the
            cards hide their checkboxes from a viewer, so this is belt and
            braces — but `refresh()` can rewrite the session mid-visit, and a
            selection built as an editor and spent after a demotion is a request
            that round-trips to a 403 for no reason. The destination dialog a few
            lines below is gated for exactly the same reason. */}
        {canWrite && (
          <InboxBulkActionBar
            selectedCount={selectedIncidentIdsInView.length}
            isPending={isBulkPending}
            onAction={request => { void handleInboxBulkAction(request) }}
            onClear={clearIncidentSelection}
          />
        )}
        </SectionSuspense>
        </TabsContent>
      )}

      {section === 'audit' && (
        <TabsContent value="audit" className="space-y-6">
        <SectionSuspense section="audit">
        <AlertAuditPanel
          slug={slug}
          deliveries={deliveries}
          isLoading={deliveriesLoading}
          isError={deliveriesFailed}
          refreshQuery={deliveriesQuery}
          // "Has its own rows", not `isSuccess`: a page revisited after a failed
          // refresh shows cached rows, and the paging has to describe those.
          deliveriesQuery={{ isSuccess: deliveries !== undefined, isPlaceholderData: deliveriesPlaceholder }}
          pinnedDelivery={pinnedDelivery}
          focusDeliveryId={focusDeliveryId}
          focusItemKey={focusItemKey}
          // The filters the request used, so an unknown `?scan=` that was
          // degraded to "All" does not read as an active filter.
          deliveryFilters={activeDeliveryFilters}
          onDeliveryFiltersChange={setDeliveryFilters}
          deliveryOffset={deliveryOffset}
          onDeliveryOffsetChange={setDeliveryOffset}
          deliveryLimit={DELIVERY_PAGE_SIZE}
          failedCount={tabCounts.failedDeliveries}
          destinations={destinations}
          allRules={allRules}
          scans={scans}
        />
        </SectionSuspense>
        </TabsContent>
      )}
      </>
      )}
      </Tabs>

      {/* Gated on the role as well as on the open state: `refresh()` can
          rewrite the session mid-visit, and a create form left open across a
          demotion would still POST its Create. */}
      {canWrite && destinationDialog && (
        <DestinationDialog
          key={destinationDialogOpenings}
          slug={slug}
          target={destinationDialog}
          project={project}
          isDemo={isDemo}
          onClose={closeDestinationDialog}
          onCreated={handleDestinationCreated}
        />
      )}
    </PageContainer>
  )
}
