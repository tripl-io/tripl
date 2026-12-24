/**
 * The event form's draft: what the controls hold, how it follows a newer copy
 * of the event, and the request body it becomes.
 */
import type { Event as TEvent, MetaFieldDefinition } from '@/types'
import type { EventStatus } from '@/lib/eventStatus'
import { changedFields, mergeList, mergeRecord, sameValue, type RebaseOptions } from '@/lib/draftRebase'
import type { EventSeed } from './duplicateEvent'
import {
  normalizeMetricBreakdownColumns,
  normalizeNumberFieldValue,
  sunsetInputValue,
  sunsetIsoValue,
} from './eventFormValues'

/** One answer to "is this being retired, when, and what replaces it". */
export interface EventLifecycle {
  status: EventStatus
  /** A `datetime-local` value, in the reader's zone. */
  sunsetAt: string
  supersededBy: string
}

export interface EventDraft {
  etId: string
  name: string
  title: string
  description: string
  lifecycle: EventLifecycle
  ownerId: string
  metricBreakdownColumns: string[]
  tags: string[]
  fieldValues: Record<string, string>
  /**
   * A list per field, even where only one value is allowed: a field with
   * `allow_multiple` carries several rows, and one shape for both keeps every
   * read site from having to ask which kind it is holding.
   */
  metaValues: Record<string, string[]>
}

export function eventToDraft(event: TEvent): EventDraft {
  const metaValues: Record<string, string[]> = {}
  for (const mv of event.meta_values) {
    ;(metaValues[mv.meta_field_definition_id] ??= []).push(mv.value)
  }
  return {
    etId: event.event_type_id,
    name: event.name,
    title: event.title ?? '',
    description: event.description ?? '',
    lifecycle: {
      status: event.status,
      sunsetAt: sunsetInputValue(event.sunset_at),
      supersededBy: event.superseded_by_event_id ?? '',
    },
    ownerId: event.owner_id ?? '',
    metricBreakdownColumns: normalizeMetricBreakdownColumns(event.metric_breakdown_columns ?? []),
    tags: event.tags?.map(tag => tag.name) ?? [],
    fieldValues: Object.fromEntries(event.field_values.map(fv => [fv.field_definition_id, fv.value])),
    metaValues,
  }
}

/**
 * What a new event starts from. A duplicate starts as Draft: the source's Live
 * or Implemented would claim data the new event does not have. Its sunset date
 * and successor are the source's lifecycle, and stay behind with it.
 */
export function newEventDraft(seed: EventSeed | undefined, eventTypeId: string): EventDraft {
  return {
    etId: seed?.eventTypeId ?? eventTypeId,
    name: seed?.name ?? '',
    title: seed?.title ?? '',
    description: seed?.description ?? '',
    lifecycle: { status: 'draft', sunsetAt: '', supersededBy: '' },
    ownerId: seed?.ownerId ?? '',
    metricBreakdownColumns: normalizeMetricBreakdownColumns(seed?.metricBreakdownColumns ?? []),
    tags: seed?.tags ?? [],
    // Copied as stored, `${token}` values included; they are authored on the
    // new event, which has no scan behind it yet.
    fieldValues: { ...seed?.fieldValues },
    metaValues: { ...seed?.metaValues },
  }
}

/**
 * A field emptied by the reader and one that never had a value are the same
 * thing. Without this, a value typed and erased again would count as an edit
 * and hide one a colleague has saved since.
 */
function filled(values: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(values).filter(([, value]) => value !== ''))
}

/** {@link filled} for lists: a box typed in and erased leaves `['']` behind. */
function filledLists(values: Record<string, string[]>): Record<string, string[]> {
  return Object.fromEntries(
    Object.entries(values)
      .map(([id, list]) => [id, list.filter(value => value !== '')] as const)
      .filter(([, list]) => list.length > 0),
  )
}

/** The lifecycle as the form shows it: without a date or successor only a deprecated event has. */
function shownLifecycle(lifecycle: EventLifecycle): EventLifecycle {
  return lifecycle.status === 'deprecated' ? lifecycle : { status: lifecycle.status, sunsetAt: '', supersededBy: '' }
}

/**
 * All or nothing, like the control it is. A date left behind a status that was
 * picked and then taken back is not on screen, so it is not an edit.
 */
function mergeLifecycle(draft: EventLifecycle, base: EventLifecycle, next: EventLifecycle): EventLifecycle {
  if (sameValue(base, next)) return draft
  return sameValue(shownLifecycle(draft), shownLifecycle(base)) ? next : draft
}

/**
 * How a draft follows a newer copy of the event it edits. The meta fields say
 * which of them hold several values: those merge value by value, because the
 * reader edits one chip, not the whole list.
 */
export function eventDraftRebase(metaFields: readonly MetaFieldDefinition[]): RebaseOptions<EventDraft> {
  const multiple = metaFields.filter(field => field.allow_multiple).map(field => field.id)
  return {
    merge: {
      lifecycle: mergeLifecycle,
      tags: mergeList,
      metricBreakdownColumns: mergeList,
      fieldValues: (draft, base, next) => mergeRecord(filled(draft), filled(base), filled(next)),
      metaValues: (draft, base, next) => {
        const [mine, before, theirs] = [filledLists(draft), filledLists(base), filledLists(next)]
        const merged = mergeRecord(mine, before, theirs)
        for (const id of multiple) merged[id] = mergeList(mine[id] ?? [], before[id] ?? [], theirs[id] ?? [])
        return filledLists(merged)
      },
    },
  }
}

/** The lifecycle in the request body: sending one part sends all of it. */
const EVENT_PAYLOAD_UNITS = [['status', 'sunset_at', 'superseded_by_event_id']] as const

/**
 * The body a save sends for `draft`; `stored` is the draft of the saved event.
 */
export function eventPayload(
  draft: EventDraft,
  {
    stored,
    metaFields,
    numberFieldIds,
  }: {
    stored: EventDraft | null
    metaFields: readonly MetaFieldDefinition[]
    numberFieldIds: ReadonlySet<string>
  },
) {
  return {
    event_type_id: draft.etId,
    name: draft.name,
    title: draft.title.trim(),
    description: draft.description,
    status: draft.lifecycle.status,
    owner_id: draft.ownerId || null,
    sunset_at: draft.lifecycle.status === 'deprecated' ? sunsetIsoValue(draft.lifecycle.sunsetAt) : null,
    metric_breakdown_columns: draft.metricBreakdownColumns,
    tags: draft.tags,
    field_values: Object.entries(draft.fieldValues)
      .filter(([, v]) => v !== '')
      .map(([k, v]) => ({
        field_definition_id: k,
        // `1,5` from a comma-locale keyboard goes out as `1.5`; a stored
        // value left alone goes back untouched, so it is not made authored.
        value: numberFieldIds.has(k) && v !== stored?.fieldValues[k] ? normalizeNumberFieldValue(v) : v,
      })),
    meta_values: Object.entries(draft.metaValues).flatMap(([k, values]) => {
      // Submit what the control SHOWS. A field that held several values and
      // then lost `allow_multiple` renders as a single input on `values[0]`;
      // sending the rest would 422 the save and strand the event on a
      // setting the author may not own.
      const allowMultiple = metaFields.find(mf => mf.id === k)?.allow_multiple ?? false
      const visible = allowMultiple ? values : values.slice(0, 1)
      return visible
        .filter(value => value !== '')
        .map(value => ({ meta_field_definition_id: k, value }))
    }),
  }
}

const byId = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0)

/**
 * The body of an update: `eventPayload` plus what only a saved event has. Values
 * are in id order, so two bodies compared with each other differ only where the
 * event does, not in the order the boxes were filled.
 */
function eventUpdatePayload(draft: EventDraft, options: Parameters<typeof eventPayload>[1]) {
  const payload = eventPayload(draft, options)
  return {
    ...payload,
    field_values: payload.field_values.toSorted((a, b) => byId(a.field_definition_id, b.field_definition_id)),
    meta_values: payload.meta_values.toSorted((a, b) =>
      byId(a.meta_field_definition_id, b.meta_field_definition_id)),
    // Cleared alongside the sunset date when the event leaves `deprecated`:
    // both answer "this is being retired, here is what to do about it", and a
    // successor left behind on a live event documents a retirement that was
    // called off.
    superseded_by_event_id: draft.lifecycle.status === 'deprecated' ? draft.lifecycle.supersededBy || null : null,
  }
}

/** What saving `draft` changes on an event whose saved copy is `base`. */
export function eventUpdatePatch(
  draft: EventDraft,
  base: EventDraft,
  options: Omit<Parameters<typeof eventPayload>[1], 'stored'>,
) {
  const withStored = { ...options, stored: base }
  return changedFields(
    eventUpdatePayload(draft, withStored),
    eventUpdatePayload(base, withStored),
    EVENT_PAYLOAD_UNITS,
  )
}

export type EventUpdatePatch = ReturnType<typeof eventUpdatePatch>

/** Whether the server replaces a whole set with what `patch` carries. */
export function replacesSets(patch: EventUpdatePatch): boolean {
  return (['tags', 'metric_breakdown_columns', 'field_values', 'meta_values'] as const).some(key => key in patch)
}
