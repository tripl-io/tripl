import { Fragment } from 'react'
import type { DeadEvent, DeadEventsResponse } from '@/api/reconciliation'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { Panel } from '@/components/settings/kit'
import { SectionSkeleton } from '@/components/states'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Switch } from '@/components/ui/switch'
import { countOf } from '@/lib/plural'
import { DeadRow } from './DeadRow'
import { ListFooter } from './ListFooter'
import { DEAD_DAYS, PAGE_SIZE } from './reconciliationHelpers'

export function MissingEventsPanel({
  slug,
  dead,
  allDeadItems,
  deadItems,
  shownDeadItems,
  deadPlaceholders,
  deadTypesDiffer,
  grouped,
  groupByType,
  onGroupByTypeChange,
  onShowMore,
  onArchive,
  canWrite,
  canArchive,
  onFeatureBranch,
  hasDeadSelection,
  selectedDeadIdsCount,
  selectedDead,
  allDeadSelected,
  someDeadSelected,
  archivePending,
  archiveNotice,
  deadError,
  isError,
  error,
  isLoading,
  onRetry,
  searchTrimmed,
  onToggleSelectAll,
  onToggleSelect,
}: {
  slug: string | undefined
  dead: DeadEventsResponse | undefined
  allDeadItems: DeadEvent[]
  deadItems: DeadEvent[]
  shownDeadItems: DeadEvent[]
  deadPlaceholders: number
  deadTypesDiffer: boolean
  grouped: boolean
  groupByType: boolean
  onGroupByTypeChange: (checked: boolean) => void
  onShowMore: () => void
  onArchive: () => void
  canWrite: boolean
  canArchive: boolean
  onFeatureBranch: boolean
  hasDeadSelection: boolean
  selectedDeadIdsCount: number
  selectedDead: ReadonlySet<string>
  allDeadSelected: boolean
  someDeadSelected: boolean
  archivePending: boolean
  archiveNotice: string | null
  deadError: string | null
  isError: boolean
  error: unknown
  isLoading: boolean
  onRetry: () => void
  searchTrimmed: string
  onToggleSelectAll: () => void
  onToggleSelect: (id: string) => void
}) {
  return (
    <Panel
      title="Missing events"
      // Name the window and the population. Coverage links here from its
      // "Missing events" panel, so leaving this as "not seen recently"
      // made two adjacent surfaces look like they disagreed about the same
      // question. Both now compute over DEAD_EVENT_DAYS. This list
      // also keeps placeholder-named events, which Coverage and Home leave
      // out, so the subtitle says how many.
      subtitle={
        <>
          <span className="block">{`Implemented events with no data in the last ${DEAD_DAYS} days${
            onFeatureBranch ? ' · main branch' : ''
          }`}</span>
          {deadPlaceholders > 0 && (
            <span className="block">
              Includes {countOf(deadPlaceholders, 'event', 'events')} with placeholder names,
              not counted on Home or Coverage.
            </span>
          )}
        </>
      }
      right={
        canArchive && deadItems.length > 0 ? (
          <Button
            variant="outline"
            size="sm"
            disabled={!hasDeadSelection || archivePending}
            onClick={onArchive}
            title="Archive the selected planned events"
          >
            {archivePending
              ? 'Archiving…'
              : hasDeadSelection
                ? `Archive ${selectedDeadIdsCount} selected`
                : 'Archive selected'}
          </Button>
        ) : undefined
      }
    >
      {allDeadItems.length > 0 && (
        // The advice says when archiving is right rather than "often
        // expected", which hinted it was often wrong without saying when.
        // "Planned" also disagreed with the "Implemented" subtitle.
        <div className="flex flex-col gap-1.5 px-4 py-2">
          <p className="text-caption text-fg-tertiary">
            Seasonal or rarely fired events can show up here; archive only what you have
            retired.
          </p>
          {deadTypesDiffer && (
            <label className="flex w-fit items-center gap-2 text-caption text-fg-secondary">
              <Switch checked={groupByType} onCheckedChange={onGroupByTypeChange} />
              Group by event type
            </label>
          )}
          {canArchive && deadItems.length > 0 && (
            <div className="flex items-center gap-2.5">
              <Checkbox
                id="dead-select-all"
                // Mixed while only some rows are picked; a click from there
                // clears the selection.
                checked={allDeadSelected ? true : someDeadSelected ? 'indeterminate' : false}
                onCheckedChange={onToggleSelectAll}
                aria-label="Select all shown missing events"
              />
              <label
                htmlFor="dead-select-all"
                className="text-caption text-fg-secondary"
              >
                Select all
              </label>
            </div>
          )}
        </div>
      )}
      {canWrite && onFeatureBranch && deadItems.length > 0 && (
        <div className="px-4 pb-2 text-micro text-fg-tertiary">
          Missing events are checked on the main branch, and archiving them changes main. Switch
          to main to archive them.
        </div>
      )}
      {archiveNotice && (
        <div role="status" className="px-4 pb-2 text-caption text-fg-secondary">
          {archiveNotice}
        </div>
      )}
      {deadError && (
        <div
          className="px-4 pb-2 text-caption text-danger"
          role="alert"
        >
          {deadError}
        </div>
      )}
      {isError && (
        <div className="p-4">
          <ErrorState
            title="Missing events unavailable"
            error={error}
            onRetry={onRetry}
            compact
          />
        </div>
      )}
      {isLoading && (
        <SectionSkeleton variant="rows" rows={3} label="Loading missing events…" />
      )}
      {dead && allDeadItems.length > 0 && deadItems.length === 0 && (
        <EmptyState size="sm" headingLevel={3} title={`No missing event matches “${searchTrimmed}”`} />
      )}
      {dead && dead.items.length === 0 && !isError && (
        <EmptyState size="sm" headingLevel={3} title={`No missing events in the last ${dead.days} days`} />
      )}
      {shownDeadItems.map((item, index) => (
        <Fragment key={item.event_id}>
          {grouped && item.event_type_name !== shownDeadItems[index - 1]?.event_type_name && (
            <div className="micro-label border-t px-4 pb-1 pt-2 text-fg-tertiary border-border-subtle">
              {item.event_type_name ?? 'No event type'}
            </div>
          )}
          <DeadRow
            item={item}
            slug={slug}
            selected={selectedDead.has(item.event_id)}
            onToggle={canArchive ? onToggleSelect : undefined}
            showType={deadTypesDiffer && !grouped}
          />
        </Fragment>
      ))}
      <ListFooter
        shown={shownDeadItems.length}
        total={deadItems.length}
        pageSize={PAGE_SIZE}
        onMore={onShowMore}
      />
    </Panel>
  )
}
