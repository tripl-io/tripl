import { memo, useState } from 'react'
import { Link, Navigate, useLocation, useParams } from 'react-router-dom'
import { FileQuestion } from 'lucide-react'
import { useConfirm } from '@/hooks/useConfirm'
import { useActiveBranchId } from '@/hooks/useBranch'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { ReadOnlyNotice } from '@/components/states'
import { getMonitoringPath } from '@/lib/monitoring'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { useCanWriteProject } from '@/lib/permissions'

import { BulkActionBar } from './events/BulkActionBar'
import { EventsHeader, EventTypeDriftBadges } from './events/EventsHeader'
import { EventsTable } from './events/EventsTable'
import { EventsFirstRun } from './events/EventsFirstRun'
import { EventsToolbar } from './events/EventsToolbar'
import { ReviewQueueNote } from './events/ReviewQueueNote'
import { TabMetricsCard } from './events/TabMetricsCard'
import { tabDefaultStatuses } from './events/useEventsQuery'
import { useEventsRouteState } from './events/useEventsRouteState'
import { useEventsBulkActions } from './events/list-parts/useEventsBulkActions'
import { useEventsCsvExport } from './events/list-parts/useEventsCsvExport'
import { useEventsListState } from './events/list-parts/useEventsListState'

const MemoTabMetricsCard = memo(TabMetricsCard)

interface EventsPageProps {
  /** Lock the page to a single event type (by name), decoupling it from the
   *  `:tab` route segment. Set when embedding the table in another surface. */
  lockType?: string
  /** Embedded mode: hide the page-level header + aggregate chart and drop the
   *  full-height min-height so the table fits inside a host container/tab. */
  embedded?: boolean
}

/**
 * `/events/:tab/:eventId` is a link to the editor. The redirect happens here,
 * before the list mounts: rendered inside the page it ran after every list,
 * tag, count, signal and metrics query had already been sent, all thrown away
 * by the navigation.
 *
 * A viewer cannot edit, so the same link takes them to the event's read view,
 * the monitoring detail page, instead of an editable-looking form.
 */
export default function EventsPage(props: EventsPageProps = {}) {
  const { slug, tab, eventId } = useParams<{ slug: string; tab?: string; eventId?: string }>()
  const { search } = useLocation()
  const canWrite = useCanWriteProject()
  if (slug && eventId && !canWrite) {
    return (
      <Navigate
        to={`${getMonitoringPath(slug, { scope_type: 'event', scope_ref: eventId })}${search}`}
        replace
      />
    )
  }
  if (slug && eventId) {
    const activeTab = props.lockType || tab || 'all'
    // Carry the query string through. `?branch=` is the one that matters: the
    // branch provider reads it only when it mounts, so dropping it here turns a
    // shared branch-diff link into a main-plan edit — which then renders a
    // normal form and 404s at Save, because the read is lenient and the write
    // is not. useEventsRouteState.openEvent already preserves them on the way in.
    return <Navigate to={projectPath(currentOrgSlug(), slug, `/events/${activeTab}/${eventId}/edit${search}`)} replace />
  }
  return <EventsListPage {...props} />
}

function EventsListPage({ lockType, embedded = false }: EventsPageProps) {
  const {
    activeTab,
    openEvent,
    openNewEvent,
    showForm,
    slug,
  } = useEventsRouteState(lockType)
  const branchId = useActiveBranchId()
  // Viewers read the plan; every create, bulk, reorder and edit affordance is
  // an editor's, and each used to end in a 403 toast.
  const canWrite = useCanWriteProject()
  const { search: locationSearch } = useLocation()
  // Same shape as showForm above: the toolbar entry flips a flag and the
  // render below redirects, so both authoring surfaces are reached the one way.
  const [showBulk, setShowBulk] = useState(false)
  const { confirm, dialog } = useConfirm()

  const state = useEventsListState({
    slug,
    activeTab,
    branchId,
    canWrite,
    openEvent,
    confirm,
  })
  const {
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
  } = state

  const {
    lockingSweep,
    handleClearSelection,
    handleBulkDelete,
    handleBulkSetStatus,
    handleBulkMarkReviewed,
    handleBulkAssignOwner,
    handleSelectAllMatching,
  } = useEventsBulkActions({
    slug,
    branchId,
    sweepKey,
    usersById,
    rawEvents: queryState.rawEvents,
    selectedEventIds: selection.selectedEventIds,
    selectedVisibleEventIds: selection.selectedVisibleEventIds,
    mutations,
    confirm,
    applyColumnFilters,
    fetchAllMatching: queryState.fetchAllMatching,
    selectAll: selection.selectAll,
    clearSelection: selection.clearSelection,
  })

  const { isExporting, canExportCsv, handleExportCsv } = useEventsCsvExport({
    slug,
    activeTab,
    activeTypeName: activeEt?.name ?? null,
    eventTypesById: filteringState.eventTypesById,
    usersById,
    fieldDefsById: filteringState.allFieldDefs,
    fieldColumns: viewState.visibleFieldColumns,
    metaFields: viewState.visibleMetaFields,
    hideStatus: viewState.hideStatus,
    hideReviewed: viewState.hideReviewed,
    hideTags: viewState.hideTags,
    hideLastSeen: viewState.hideLastSeen,
    hideOwner: viewState.hideOwner,
    eventsQuery: queryState.eventsQuery,
    applyColumnFilters,
    fetchAllMatching: queryState.fetchAllMatching,
  })

  // Editing is a full page, not an inline Sheet. The "New event" action toggles
  // showForm, which is redirected here to the dedicated new route (row edits
  // navigate to /events/:tab/:eventId, which EventsPage redirects before this
  // component mounts).
  // Always keep the :tab segment so the new/edit routes (/events/:tab/new and
  // /events/:tab/:eventId/edit) match — '/events/new' would otherwise resolve to
  // the /events/:tab list route with tab='new'. tab='all' is handled everywhere.
  // The query string travels too, for the `?branch=` reason given above.
  const eventsBase = projectPath(currentOrgSlug(), slug, `/events/${activeTab}`)
  if (slug && showForm) {
    return <Navigate to={`${eventsBase}/new${locationSearch}`} replace state={{ viaEventsList: true }} />
  }
  if (slug && showBulk) {
    return <Navigate to={`${eventsBase}/bulk${locationSearch}`} replace />
  }

  // A type tab that names no type: a stale bookmark to a deleted or renamed
  // type used to list every event under that type's heading.
  if (queryState.isUnknownTab && !blockingError) {
    return (
      <EmptyState
        icon={FileQuestion}
        title="Unknown event type"
        description={`This project has no event type named "${activeTab}". It may have been renamed or deleted.`}
        action={
          embedded ? undefined : (
            <Button asChild size="sm" variant="outline">
              <Link to={projectPath(currentOrgSlug(), slug, `/events${locationSearch}`)}>Show all events</Link>
            </Button>
          )
        }
      />
    )
  }

  return (
    <div
      // The table's scroller measures itself against this root.
      data-events-page=""
      className={embedded ? 'flex min-h-[420px] flex-col' : 'flex min-h-[calc(100vh-7rem)] flex-col'}
      // Room for the floating bulk bar, so it never sits over the table's last
      // rows and footer while a selection is open.
      style={canWrite && selection.selectedCount > 0 ? { paddingBottom: '7rem' } : undefined}
    >
      {dialog}

      {!embedded && (
        <EventsHeader
          total={queryState.total}
          totalPending={queryState.eventsQuery.isPending}
          columnFilter={
            isClientFiltered
              ? { matching: filteringState.events.length, checked: queryState.rawEvents.length }
              : null
          }
          inReviewCount={pageData.inReviewCount}
          inReviewPending={pageData.inReviewCountPending}
          projectTotalSignal={signalsState.projectTotalSignal}
          eventTypeSignals={signalsState.eventTypeSignals}
          signalsPending={signalsState.signalsPending}
          signalsError={signalsState.signalsError}
          activeType={activeEt}
          activeTab={activeTab}
          slug={slug}
          typeDrifts={shownTypeDrifts}
          hideStats={hasNoEvents}
        />
      )}
      {/* The embedded table (an event type's detail view) has no header, and
          the rows no longer carry the badge, so the type's drift
          shows here or nowhere. */}
      {embedded && slug && shownTypeDrifts.length > 0 && (
        <div className="mb-3 flex items-center">
          <EventTypeDriftBadges slug={slug} typeDrifts={shownTypeDrifts} namesType={!!activeEt} />
        </div>
      )}

      {blockingError && (
        <ErrorState
          title="Could not load events"
          description="The tracking plan did not load. Check your connection and try again."
          error={blockingError}
          onRetry={retryLoad}
        />
      )}

      {!blockingError && (
        <>
          {!canWrite && <ReadOnlyNotice className="mb-3" />}
          {activeTab === 'review' && !hasNoEvents && <ReviewQueueNote canWrite={canWrite} />}
          {hasNoEvents ? (
            <EventsFirstRun
              slug={slug}
              canWrite={canWrite}
              noEventTypes={pageData.eventTypesLoaded && pageData.eventTypes.length === 0}
              onNewEvent={openNewEvent}
              onBulkNew={() => setShowBulk(true)}
            />
          ) : (
            <EventsToolbar
              search={queryState.search}
              onSearchChange={queryState.setSearch}
              isFilterPending={queryState.isFilterPending}
              filterStatuses={queryState.filterStatuses}
              tabDefaultStatuses={tabDefaultStatuses(activeTab)}
              onFilterStatusesChange={queryState.setFilterStatuses}
              filterSilentDays={queryState.filterSilentDays}
              onFilterSilentDaysChange={queryState.setFilterSilentDays}
              filterReviewed={queryState.filterReviewed}
              onFilterReviewedChange={queryState.setFilterReviewed}
              filterOpenQuestions={queryState.filterOpenQuestions}
              filterOwnedByMe={queryState.filterOwnedByMe}
              onFilterOwnedByMeChange={queryState.setFilterOwnedByMe}
              filterNeedsOwner={queryState.filterNeedsOwner}
              onFilterNeedsOwnerChange={queryState.setFilterNeedsOwner}
              onFilterOpenQuestionsChange={queryState.setFilterOpenQuestions}
              filterProperty={queryState.filterProperty}
              onClearFilterProperty={() => queryState.setFilterProperty('')}
              sortOrder={queryState.sort}
              onSortOrderChange={queryState.setSort}
              healthAvailable={healthAvailable && activeTab !== 'archived'}
              typeHidden={!!activeEt}
              hasActiveFilters={viewState.hasActiveFilters}
              onClearFilters={viewState.clearAllFilters}
              savedViews={savedViewsState.savedViews}
              activeSavedViewName={savedViewsState.activeSavedViewName}
              savedViewName={savedViewsState.savedViewName}
              onSavedViewNameChange={savedViewsState.setSavedViewName}
              onSaveCurrentView={() => { void savedViewsState.saveCurrentView() }}
              showSavedViews={!embedded}
              onApplySavedView={savedViewsState.applySavedView}
              onDeleteSavedView={name => void savedViewsState.deleteSavedView(name)}
              columnsMenuOpen={colMenuOpen}
              onColumnsMenuOpenChange={setColMenuOpen}
              hiddenColumns={hiddenColumns}
              hideLastSeen={viewState.hideLastSeen}
              reviewedPinned={activeTab === 'review'}
              offscreenColumnCount={offscreenColumnCount}
              fieldColumns={filteringState.fieldColumns}
              metaFields={pageData.metaFields}
              onToggleColumn={toggleColumn}
              onExportCsv={handleExportCsv}
              canExport={canExportCsv}
              isExporting={isExporting}
              onNewEvent={canWrite ? openNewEvent : undefined}
              onBulkNew={canWrite ? () => setShowBulk(true) : undefined}
            />
          )}

          <BulkActionBar
            selectedCount={canWrite ? selection.selectedCount : 0}
            selectedVisibleCount={selection.selectedVisibleEventIds.length}
            // Under a column filter the server total is not the match count,
            // so the button offers "all matching" without a number.
            matchingTotal={isClientFiltered ? null : queryState.total}
            onSelectAllMatching={() => { void handleSelectAllMatching() }}
            isSelectingAll={lockingSweep !== null}
            isDeleting={mutations.bulkDeleteMut.isPending}
            isUpdating={mutations.bulkUpdateMut.isPending || mutations.bulkUndoMut.isPending}
            onSetStatus={handleBulkSetStatus}
            onMarkReviewed={handleBulkMarkReviewed}
            onAssignOwner={handleBulkAssignOwner}
            owners={owners.people}
            onDelete={() => { void handleBulkDelete() }}
            onClear={handleClearSelection}
          />

          {slug && !embedded && !hasNoEvents && (
            <MemoTabMetricsCard
              slug={slug}
              activeEt={activeEt}
              activeTabLabel={viewState.activeTabLabel}
              activeTabSignal={viewState.activeTabSignal}
              isOpen={viewState.isTabChartOpen}
              onOpenChange={viewState.setIsTabChartOpen}
              branchId={branchId}
              filters={chartFilters}
              unappliedFilters={chartUnappliedFilters}
            />
          )}

          {!hasNoEvents && (
          <div
            className="rounded-card border overflow-hidden border-border"
          >
            <EventsTable
              tableScrollRef={virtualization.tableScrollRef}
              tableRef={tableRef}
              isTabChartOpen={viewState.isTabChartOpen}
              dndSensors={dndSensors}
              handleDragEnd={handleDragEnd}
              visibleEventIds={selection.visibleEventIds}
              canReorder={canReorder}
              allVisibleSelected={selection.allVisibleSelected}
              someVisibleSelected={selection.someVisibleSelected}
              toggleAllVisibleSelected={selection.toggleAllVisibleSelected}
              activeEt={activeEt}
              hideStatus={viewState.hideStatus}
              hideReviewed={viewState.hideReviewed}
              hideMonitor={viewState.hideMonitor}
              hideHealth={hideHealth}
              healthByEvent={healthByEvent}
              hideOwner={viewState.hideOwner}
              hideDelta={viewState.hideDelta}
              usersById={usersById}
              hideTags={viewState.hideTags}
              hideLastSeen={viewState.hideLastSeen}
              allTags={pageData.allTags}
              filterTag={queryState.filterTag}
              setFilterTag={queryState.setFilterTag}
              visibleFieldColumns={viewState.visibleFieldColumns}
              fieldFilters={queryState.fieldFilters}
              updateFieldFilter={queryState.updateFieldFilter}
              fieldEnumOptions={filteringState.fieldEnumOptions}
              visibleMetaFields={viewState.visibleMetaFields}
              metaFilters={queryState.metaFilters}
              updateMetaFilter={queryState.updateMetaFilter}
              events={filteringState.events}
              total={queryState.total}
              loadedCount={queryState.rawEvents.length}
              isClientFiltered={isClientFiltered}
              isScanningForMatches={virtualization.isScanningForMatches}
              isLoading={queryState.eventsQuery.isPending}
              virtualize={virtualization.virtualize}
              virtualItems={virtualization.virtualItems}
              visibleRange={virtualization.visibleRange}
              totalVirtualSize={virtualization.totalVirtualSize}
              measureRow={virtualization.measureRow}
              colCount={colCount}
              expandedCell={expandedCell}
              eventWindowMetricsByEvent={rowMetrics.eventWindowMetricsByEvent}
              eventRowSignals={rowMetrics.eventRowSignals}
              metaValuesByEvent={filteringState.metaValuesByEvent}
              eventTypesById={filteringState.eventTypesById}
              slug={slug!}
              selectedSet={selection.selectedSet}
              getFieldValue={filteringState.getFieldValue}
              getFieldValueRow={filteringState.getFieldValueRow}
              toggleEventSelected={selection.toggleEventSelected}
              selectMany={selection.selectMany}
              onToggleExpandedCell={onToggleExpandedCell}
              onRowAction={onRowAction}
              // Lets a zero-row table explain which query came back empty
              // instead of always offering "create your first event".
              emptyContext={{
                activeTab,
                hasActiveFilters: viewState.hasActiveFilters,
                search: queryState.search,
                typeLabel: activeEt?.display_name,
              }}
              onNewEvent={canWrite ? openNewEvent : undefined}
              onClearFilters={viewState.clearAllFilters}
              sortOrder={queryState.sort}
              onSortOrderChange={queryState.setSort}
              rowMetricsSettled={rowMetrics.rowMetricsSettled}
              createdIds={createdIds}
            />
          </div>
          )}
        </>
      )}
    </div>
  )
}
