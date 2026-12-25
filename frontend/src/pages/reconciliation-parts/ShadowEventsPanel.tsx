import { Inbox } from 'lucide-react'
import type { ShadowEvent, ShadowEventStatus } from '@/api/reconciliation'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { Chip } from '@/components/primitives/chip'
import { Panel } from '@/components/settings/kit'
import { SectionSkeleton } from '@/components/states'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { SegmentedControl } from '@/components/ui/segmented-control'
import { formatNumber } from '@/lib/format'
import { ListFooter } from './ListFooter'
import { ShadowRow } from './ShadowRow'
import {
  COVERAGE_DAYS,
  PAGE_SIZE,
  SHADOW_TABS,
  SHADOW_TAB_LABEL,
  type BulkProgress,
} from './reconciliationHelpers'

interface ShadowSummary {
  items: ShadowEvent[]
  total: number
  new_count: number
}

export function ShadowEventsPanel({
  slug,
  shadowStatus,
  onSelectTab,
  shadow,
  isError,
  error,
  isLoading,
  isFetching,
  isFetchingNextPage,
  hasNextPage,
  onRetry,
  onFetchNextPage,
  loadedShadowCount,
  shadowIsEmpty,
  shadowNoMatch,
  debouncedSearch,
  shadowSelectable,
  newShadowItems,
  selectedShadowItems,
  acceptableShadowItems,
  allShadowSelected,
  bulkRunning,
  onToggleSelectAll,
  onBulkAccept,
  onBulkDismiss,
  bulkProgress,
  bulkNotice,
  checkingAcceptIds,
  acceptingId,
  isAcceptPending,
  acceptPendingId,
  dismissPendingId,
  eventTypes,
  selectedEventType,
  rowError,
  canWrite,
  selectedShadow,
  onAccept,
  onDismiss,
  onSelectEventType,
  onConfirmAccept,
  onCancelAccept,
  onToggleSelect,
}: {
  slug: string | undefined
  shadowStatus: ShadowEventStatus
  onSelectTab: (tab: ShadowEventStatus) => void
  shadow: ShadowSummary | undefined
  isError: boolean
  error: unknown
  isLoading: boolean
  isFetching: boolean
  isFetchingNextPage: boolean
  hasNextPage: boolean
  onRetry: () => void
  onFetchNextPage: () => void
  loadedShadowCount: number
  shadowIsEmpty: boolean
  shadowNoMatch: boolean
  debouncedSearch: string
  shadowSelectable: boolean
  newShadowItems: ShadowEvent[]
  selectedShadowItems: ShadowEvent[]
  acceptableShadowItems: ShadowEvent[]
  allShadowSelected: boolean
  bulkRunning: boolean
  onToggleSelectAll: () => void
  onBulkAccept: () => void
  onBulkDismiss: () => void
  bulkProgress: BulkProgress | null
  bulkNotice: string | null
  checkingAcceptIds: ReadonlySet<string>
  acceptingId: string | null
  isAcceptPending: boolean
  acceptPendingId: string | null
  dismissPendingId: string | null
  eventTypes: ReadonlyArray<{ id: string; display_name: string }>
  selectedEventType: Record<string, string>
  rowError: Record<string, string>
  canWrite: boolean
  selectedShadow: ReadonlySet<string>
  onAccept: (item: ShadowEvent) => void
  onDismiss: (id: string) => void
  onSelectEventType: (id: string, value: string) => void
  onConfirmAccept: (item: ShadowEvent, eventTypeId: string) => void
  onCancelAccept: () => void
  onToggleSelect: (id: string) => void
}) {
  return (
    <Panel
      title="Undocumented events"
      subtitle="Seen in data, not in the tracking plan"
      // No panel tone: a queue beside the neutral Missing events panel, not
      // an alert. The warning sits on the New count alone.
      right={
        // Three views of one inbox: the shared segmented control
        // rather than a fourth hand-rolled look. Switching mid-run would
        // clear the selection and land the run's result notice in the
        // other view's panel, so it is disabled while one runs.
        <SegmentedControl
          aria-label="Undocumented event status"
          size="sm"
          value={shadowStatus}
          onChange={onSelectTab}
          options={SHADOW_TABS.map((tab) => ({
            value: tab,
            disabled: bulkRunning,
            label: (
              <>
                {SHADOW_TAB_LABEL[tab]}
                {/* The space sits outside the span: inside it, the
                    accessible name collapsed to "New250". */}
                {tab === 'new' && shadow && shadow.new_count > 0 && (
                  <>
                    {' '}
                    <Chip tone="warning" size="xs" className="tnum">
                      {formatNumber(shadow.new_count)}
                    </Chip>
                  </>
                )}
              </>
            ),
          }))}
        />
      }
    >
      {isError && (
        <div className="p-4">
          <ErrorState
            title="Undocumented events unavailable"
            error={error}
            onRetry={onRetry}
            compact
          />
        </div>
      )}
      {isLoading && (
        <SectionSkeleton variant="rows" rows={3} label="Loading undocumented events…" />
      )}
      {shadowIsEmpty &&
        (shadowStatus === 'new' ? (
          <EmptyState
            size="sm"
            icon={Inbox}
            headingLevel={3}
            title="No new undocumented events"
            description={`No undocumented events seen in the last ${COVERAGE_DAYS} days.`}
          />
        ) : (
          <EmptyState size="sm" headingLevel={3} title={`No ${shadowStatus} events`} />
        ))}
      {shadowNoMatch && (
        <EmptyState size="sm" headingLevel={3} title={`No undocumented event matches “${debouncedSearch}”`} />
      )}
      {shadowSelectable && newShadowItems.length > 0 && (
        <div className="flex flex-wrap items-center gap-2.5 px-4 py-2">
          <Checkbox
            // Mixed while only some rows are picked, and a click from there
            // clears the selection rather than selecting everything.
            checked={
              allShadowSelected ? true : selectedShadowItems.length > 0 ? 'indeterminate' : false
            }
            onCheckedChange={onToggleSelectAll}
            disabled={bulkRunning}
            aria-label="Select all shown undocumented events"
          />
          {/* The inbox's one primary; the rows' own Accept is outline. */}
          <Button
            size="sm"
            disabled={bulkRunning || acceptableShadowItems.length === 0}
            onClick={onBulkAccept}
            title="Accept the selected events that already have an event type"
          >
            {acceptableShadowItems.length > 0
              ? `Accept ${acceptableShadowItems.length} selected`
              : 'Accept selected'}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={bulkRunning || selectedShadowItems.length === 0}
            onClick={onBulkDismiss}
          >
            {selectedShadowItems.length > 0
              ? `Dismiss ${selectedShadowItems.length} selected`
              : 'Dismiss selected'}
          </Button>
          {selectedShadowItems.length > acceptableShadowItems.length && !bulkRunning && (
            <span className="text-micro text-fg-tertiary">
              Rows without an event type are accepted one at a time.
            </span>
          )}
        </div>
      )}
      {(bulkProgress || bulkNotice) && (
        <div role="status" className="px-4 pb-2 text-caption text-fg-secondary">
          {bulkProgress
            ? `${bulkProgress.action === 'accept' ? 'Accepting' : 'Dismissing'} ${bulkProgress.done} of ${bulkProgress.total}…`
            : bulkNotice}
        </div>
      )}
      {shadow?.items.map((item) => {
        const isActing =
          bulkRunning ||
          checkingAcceptIds.has(item.id) ||
          acceptPendingId === item.id ||
          dismissPendingId === item.id
        const needsEventTypeSelect = acceptingId === item.id && !item.event_type_name
        return (
          <ShadowRow
            key={item.id}
            item={item}
            slug={slug}
            isActing={isActing}
            needsEventTypeSelect={needsEventTypeSelect}
            eventTypes={eventTypes}
            selectedEventTypeId={selectedEventType[item.id] ?? ''}
            error={rowError[item.id]}
            onAccept={canWrite ? () => onAccept(item) : undefined}
            onDismiss={canWrite ? () => onDismiss(item.id) : undefined}
            onSelectEventType={(value) => onSelectEventType(item.id, value)}
            onConfirm={() => {
              const eventTypeId = selectedEventType[item.id]
              if (!eventTypeId) return
              onConfirmAccept(item, eventTypeId)
            }}
            onCancel={onCancelAccept}
            confirmDisabled={!selectedEventType[item.id] || isAcceptPending}
            selected={selectedShadow.has(item.id)}
            // The checkbox stays mounted but disabled during a bulk run, so
            // the rows do not shift sideways while it runs.
            selectDisabled={bulkRunning}
            onToggleSelect={
              shadowSelectable && item.status === 'new'
                ? () => onToggleSelect(item.id)
                : undefined
            }
          />
        )
      })}
      {shadow && (
        <ListFooter
          shown={loadedShadowCount}
          total={shadow.total}
          pageSize={PAGE_SIZE}
          loading={isFetchingNextPage}
          disabled={bulkRunning || isFetching || !hasNextPage}
          onMore={onFetchNextPage}
        />
      )}
    </Panel>
  )
}
