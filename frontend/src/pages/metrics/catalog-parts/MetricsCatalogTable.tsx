import { useMemo, useState } from 'react'
import { DndContext, closestCenter, type Announcements, type DragEndEvent } from '@dnd-kit/core'
import { SortableContext, arrayMove, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { Checkbox } from '@/components/ui/checkbox'
import { useEventsDndSensors } from '@/pages/events/useEventsDndSensors'
import type { MetricDefinitionListItem } from '@/types'
import {
  CatalogNowContext,
  METRIC_GRID,
  PHONE_CELL,
  UPDATED_CELL,
  VIEWER_GRID,
} from './metricsCatalogHelpers'
import { MetricRow } from './MetricRow'

interface MetricsCatalogTableProps {
  slug?: string
  metrics: MetricDefinitionListItem[]
  visibleMetrics: MetricDefinitionListItem[]
  existingNames: ReadonlySet<string>
  selectedIds: ReadonlySet<string>
  selectedCount: number
  allSelected: boolean
  canWrite: boolean
  canReorder: boolean
  isRefreshing: boolean
  trendPoints: number
  nowMs: number
  coachTargetId: string | null
  scenarioMetricId: string | null
  onToggleAll: () => void
  onToggleSelected: (id: string) => void
  onReorder: (metricIds: string[]) => void
}

export function MetricsCatalogTable({
  slug,
  metrics,
  visibleMetrics,
  existingNames,
  selectedIds,
  selectedCount,
  allSelected,
  canWrite,
  canReorder,
  isRefreshing,
  trendPoints,
  nowMs,
  coachTargetId,
  scenarioMetricId,
  onToggleAll,
  onToggleSelected,
  onReorder,
}: MetricsCatalogTableProps) {
  // Shared pointer+keyboard sensor pair — keyboard so the handle's injected
  // "press space to lift" instructions are actually true.
  // Held at their first value: they never change, and new ones on every render
  // would push a new drag context, re-rendering every row.
  const [sensors] = useState(useEventsDndSensors())
  const sortableIds = useMemo(() => visibleMetrics.map(m => m.id), [visibleMetrics])
  const handleDragEnd = (event: DragEndEvent) => {
    const { active: dragged, over } = event
    if (!over || dragged.id === over.id) return
    const oldIndex = metrics.findIndex(m => m.id === dragged.id)
    const newIndex = metrics.findIndex(m => m.id === over.id)
    if (oldIndex < 0 || newIndex < 0) return
    onReorder(arrayMove(metrics, oldIndex, newIndex).map(m => m.id))
  }

  // dnd-kit's own announcements read the row ids, which are UUIDs.
  const dragRow = (id: string | number) => {
    const index = visibleMetrics.findIndex(m => m.id === id)
    return { name: visibleMetrics[index]?.display_name ?? 'metric', position: index + 1 }
  }
  const announcements: Announcements = {
    onDragStart: ({ active }) => {
      const { name, position } = dragRow(active.id)
      return `Picked up ${name} at position ${position}.`
    },
    onDragOver: ({ active, over }) =>
      over
        ? `${dragRow(active.id).name} is over position ${dragRow(over.id).position}.`
        : `${dragRow(active.id).name} is not over a row.`,
    onDragEnd: ({ active, over }) =>
      over
        ? `${dragRow(active.id).name} was dropped at position ${dragRow(over.id).position}.`
        : `${dragRow(active.id).name} was not moved.`,
    onDragCancel: ({ active }) => `Moving ${dragRow(active.id).name} was cancelled.`,
  }

  // DndContext renders dnd-kit's own <div role="status"> live region as
  // an INLINE child (@dnd-kit/core 6.3.1 only portals it when an
  // `accessibility.container` DOM node is handed to it, and a ref to
  // one is null on the render that mounts the region). Left inside
  // role="table" that is a child with no permitted role — ARIA allows
  // only row, rowgroup and caption there — so axe reports
  // aria-required-children and assistive tech can no longer trust the
  // table's row structure. Hoisting the provider ABOVE the table keeps
  // the drag announcements and moves them out of the grid; it is the
  // shape EventsTable.tsx already uses. SortableContext renders no DOM
  // and every useSortable in MetricRow is still inside the provider, so
  // nothing about dragging changes.
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      onDragEnd={handleDragEnd}
      accessibility={{ announcements }}
    >
      <div
        className="overflow-x-auto transition-opacity"
        style={{ opacity: isRefreshing ? 0.6 : undefined }}
      >
        <div
          role="table"
          aria-label="Metrics"
          aria-busy={isRefreshing || undefined}
          className="md:min-w-[652px] lg:min-w-[748px]"
        >
          <div role="rowgroup">
            <div
              role="row"
              className={`${canWrite ? METRIC_GRID : VIEWER_GRID} border-b py-2 micro-label border-border-subtle text-fg-tertiary`}
            >
              {canWrite && (
                <>
                  <span role="columnheader" aria-label="Reorder" />
                  <span role="columnheader">
                    <Checkbox
                      aria-label="Select all metrics"
                      checked={allSelected ? true : selectedCount > 0 ? 'indeterminate' : false}
                      onCheckedChange={onToggleAll}
                    />
                  </span>
                </>
              )}
              <span role="columnheader" className="max-md:col-span-2">Metric</span>
              {/* The card shows these two under the name, unlabelled;
                  screen readers still get the header. */}
              <span role="columnheader" className="text-right max-md:sr-only">Latest</span>
              {/* "20 pts" said nothing about the time span; the
                  count of collections sits in the tooltip. */}
              <span
                role="columnheader"
                className={PHONE_CELL.dropped}
                title={trendPoints > 0 ? `Last ${trendPoints} collections` : undefined}
              >
                Trend
              </span>
              <span role="columnheader" className="max-md:sr-only">Status</span>
              <span role="columnheader" className={`text-right ${UPDATED_CELL}`}>Updated</span>
              {canWrite && <span role="columnheader" aria-label="Actions" />}
            </div>
          </div>
          <SortableContext
            items={sortableIds}
            strategy={verticalListSortingStrategy}
          >
            <CatalogNowContext value={nowMs}>
              <div role="rowgroup">
                {visibleMetrics.map(metric => (
                  <MetricRow
                    key={metric.id}
                    metric={metric}
                    slug={slug}
                    canReorder={canReorder}
                    canWrite={canWrite}
                    existingNames={existingNames}
                    isSelected={selectedIds.has(metric.id)}
                    onToggleSelected={onToggleSelected}
                    isCoachTarget={metric.id === coachTargetId}
                    isScenarioMetric={metric.id === scenarioMetricId}
                  />
                ))}
              </div>
            </CatalogNowContext>
          </SortableContext>
        </div>
      </div>
    </DndContext>
  )
}
