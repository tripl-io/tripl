import { useMemo, useState } from 'react'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { EVENT_ATTRIBUTE_LABEL } from '@/lib/eventAttributes'
import { EVENT_STATUS_LABELS } from '@/lib/eventStatus'
import { countOf } from '@/lib/plural'
import type { EventListItem, EventType } from '@/types'
import type { EventTypeDrift } from '../EventsHeader'
import type { BulkUpdatePatch } from '../useEventMutations'

/**
 * The rows to ask health for: every row the table has shown, while it stays
 * loaded. Scores are fetched in index-aligned batches, so the list only grows
 * at its end: following the column filters instead re-keyed every batch and
 * blanked the scores on screen. Nothing is added while `paused`.
 */
export function useHealthRows(
  shown: readonly EventListItem[],
  loaded: readonly EventListItem[],
  paused: boolean,
): readonly EventListItem[] {
  const [rows, setRows] = useState<readonly EventListItem[]>([])
  const next = useMemo(() => {
    const loadedIds = new Set(loaded.map(event => event.id))
    const kept = rows.filter(event => loadedIds.has(event.id))
    const keptIds = new Set(kept.map(event => event.id))
    const added = paused ? [] : shown.filter(event => !keptIds.has(event.id))
    return added.length === 0 && kept.length === rows.length ? rows : [...kept, ...added]
  }, [rows, shown, loaded, paused])
  if (next !== rows) setRows(next)
  return next
}

/** How a finished bulk update reads in its toast. */
export function bulkUpdateSummary(
  count: number,
  patch: BulkUpdatePatch,
  ownerName: (id: string) => string,
): string {
  const events = countOf(count, 'event', 'events')
  if (patch.status) return `Set ${events} to ${EVENT_STATUS_LABELS[patch.status]}`
  if (patch.reviewed) return `Marked ${events} ${EVENT_ATTRIBUTE_LABEL.reviewed.toLowerCase()}`
  if (patch.owner_id === null) return `Unassigned ${events}`
  if (patch.owner_id) return `Assigned ${events} to ${ownerName(patch.owner_id)}`
  return `Updated ${events}`
}

// Schema drift, once per event type. `drift_count` on a row is its
// type's count, so the loaded rows name every drifting type they cover.
export function computeTypeDrifts(
  eventTypes: readonly EventType[],
  rawEvents: readonly EventListItem[],
): EventTypeDrift[] {
  const byType = new Map<string, EventTypeDrift>()
  for (const ev of rawEvents) {
    if (!(ev.drift_count > 0)) continue
    const existing = byType.get(ev.event_type_id)
    const coach = ev.name === SCENARIO_SEEDED.schemaDriftEventName
    if (existing) {
      existing.count = Math.max(existing.count, ev.drift_count)
      existing.coach ||= coach
      continue
    }
    const type = eventTypes.find(et => et.id === ev.event_type_id)
    byType.set(ev.event_type_id, {
      eventTypeId: ev.event_type_id,
      label: type?.display_name ?? type?.name ?? 'Unknown type',
      count: ev.drift_count,
      coach,
    })
  }
  return [...byType.values()]
}
