import type {
  DuplicateCandidate,
  Event as TEvent,
  EventType,
  FieldDefinition,
  ImpactChange,
  ScanConfig,
} from '@/types'
import { REQUIRED_MESSAGE } from '@/components/forms/validation'
import { fieldRequirement } from '@/lib/eventSpec'
import type { EventStatus } from '@/lib/eventStatus'
import { jsonKeyProblem, validateJsonWithVars } from '../jsonTemplate'
import { applyEventNameFormat } from '../utils'
import { isNumberFieldValue } from '../eventFormValues'
import type { CreatedIdentity } from '../useEventIdentityProbe'

export const NO_CREATED: CreatedIdentity[] = []
export const NO_DUPLICATE_CANDIDATES: DuplicateCandidate[] = []

export type GeneratedEventName = NonNullable<ReturnType<typeof applyEventNameFormat>>
export type StoredFieldValue = { value: string; isAuthored: boolean }

/** The scan naming rule of one of `eventTypes`, by id. */
export const nameFormatOf = (eventTypes: readonly EventType[], eventTypeId: string): string | null =>
  eventTypes.find(et => et.id === eventTypeId)?.event_name_format ?? null

// Warehouse columns worth offering as a breakdown, in the order a reader
// would look for them. Three sources, and the first two are what the docs have
// described all along — "select scalar event-type fields or add another
// warehouse column manually; JSON fields are excluded"
// (website/docs/use/feature-reference.md). The redesign replaced that with
// four literals, of which no production scan queries three.
//
//  1. the selected type's scalar fields — these ARE warehouse columns, and the
//     backend's own support test measures a configured column against the
//     scan's real columns (metric_rows `_is_supported_metric_breakdown_column`);
//  2. the columns the project's scans collect scan-wide, which reserved-column
//     handling deliberately keeps OUT of field definitions, so `platform`
//     could otherwise only be typed from memory. The app VERSION column is
//     excluded here although it is collected the same way: it already has its
//     own series (Breakdowns → App version), so an event listing it as a
//     breakdown made the collector write the same row twice, and the API now
//     refuses it;
//  3. anything already stored on this event, so editing never silently drops a
//     setting the user did not touch — including a version column stored back
//     when this list offered it, which stays visible so it can be removed.
//
// Anything else stays reachable through the manual input below.
export function computeBreakdownOptions(
  sortedFields: readonly FieldDefinition[],
  scanConfigs: readonly Pick<ScanConfig, 'metric_breakdown_columns' | 'platform_column'>[] | undefined,
  metricBreakdownColumns: readonly string[],
): string[] {
  const columns: string[] = []
  const add = (column: string | null | undefined) => {
    const trimmed = (column ?? '').trim()
    if (trimmed && !columns.includes(trimmed)) columns.push(trimmed)
  }
  for (const field of sortedFields) {
    if (field.field_type !== 'json') add(field.name)
  }
  for (const config of scanConfigs ?? []) {
    for (const column of config.metric_breakdown_columns ?? []) add(column)
    add(config.platform_column)
  }
  for (const column of metricBreakdownColumns) add(column)
  return columns
}

export function computeMissingFieldLabels(
  generatedName: GeneratedEventName | null,
  sortedFields: readonly FieldDefinition[],
): string[] {
  if (!generatedName) return []
  return generatedName.missing.map(key => {
    const [column, ...path] = key.split('.')
    const field = sortedFields.find(item => item.name === column)
    if (!field) return key
    return path.length > 0 ? `${field.display_name} → ${path.join('.')}` : field.display_name
  })
}

// The server refuses malformed JSON with a 422 (`_normalize_json_template_value`,
// event_service.py); ask the same question here so Save is refused with the row
// NAMED instead of round-tripping to find out.
//
// It runs the validator over the value that will be POSTed rather than reading
// JsonEditor's own error state: the editor validates what the user TYPES, so an
// untouched field holding an invalid stored value would sail past a gate that
// trusted the child. The client validator is strictly more permissive than the
// server's, so this can let a 422 through — it can never block a save the server
// would have accepted.
export function computeInvalidJsonFieldLabels(
  sortedFields: readonly FieldDefinition[],
  fieldValues: Record<string, string>,
  storedFieldValues: ReadonlyMap<string, StoredFieldValue>,
): string[] {
  return sortedFields
    .filter(field => field.field_type === 'json')
    .filter(field => {
      const value = fieldValues[field.id] ?? ''
      // Empty is not sent at all; whitespace IS sent and `json.loads` refuses
      // it, while `validateJsonWithVars` treats it as empty.
      if (value === '') return false
      if (value.trim() === '' || validateJsonWithVars(value) !== null) return true
      // The server accepts a repeated key and keeps the last value, so this
      // refuses only what the author typed, never a stored value.
      return value !== storedFieldValues.get(field.id)?.value && jsonKeyProblem(value) !== null
    })
    .map(field => field.display_name)
}

// Number fields take text now, so the same gate names a row holding neither
// a number nor a ${variable}. Only a value the author typed: the
// backend does not validate number values, so a scan may have stored `N/A`,
// and blocking on it held the whole event hostage — the description could
// not be saved without rewriting a value that rewriting freezes against scans.
// The field itself still warns.
export function computeInvalidNumberFieldLabels(
  sortedFields: readonly FieldDefinition[],
  fieldValues: Record<string, string>,
  storedFieldValues: ReadonlyMap<string, StoredFieldValue>,
): string[] {
  return sortedFields
    .filter(field => field.field_type === 'number')
    .filter(field => {
      const value = fieldValues[field.id] ?? ''
      return value !== storedFieldValues.get(field.id)?.value && !isNumberFieldValue(value)
    })
    .map(field => field.display_name)
}

export function computeDuplicateCandidates({
  isNew,
  etId,
  generatedName,
  completedName,
  name,
  description,
  fieldValues,
}: {
  isNew: boolean
  etId: string
  generatedName: GeneratedEventName | null
  completedName: string | null
  name: string
  description: string
  fieldValues: Record<string, string>
}): DuplicateCandidate[] {
  if (!isNew || !etId) return NO_DUPLICATE_CANDIDATES
  const candidateName = generatedName ? completedName ?? '' : name.trim()
  if (!candidateName) return NO_DUPLICATE_CANDIDATES
  const trimmedDescription = description.trim()
  return [{
    name: candidateName,
    event_type_id: etId,
    ...(trimmedDescription ? { description: trimmedDescription } : {}),
    field_values: Object.entries(fieldValues)
      .filter(([, value]) => value !== '')
      .map(([fieldId, value]) => ({ field_definition_id: fieldId, value })),
  }]
}

// What this save would retire or rename, for the dependents notice (#257).
export function computeImpactChanges(
  event: Pick<TEvent, 'id'> | null,
  nextName: string,
  savedName: string | undefined,
  savedStatus: EventStatus | undefined,
  status: EventStatus,
): ImpactChange[] {
  if (!event) return []
  const out: ImpactChange[] = []
  if ((status === 'deprecated' || status === 'archived') && status !== savedStatus) {
    out.push({ kind: 'event', id: event.id, change: 'deprecate' })
  }
  if (nextName.trim() !== '' && nextName !== savedName) {
    out.push({ kind: 'event', id: event.id, change: 'rename' })
  }
  return out
}

// Everything a create would send, as one comparable string. Empty values are
// dropped the way the payload drops them, so clearing a box you typed into
// is not a change, and the branch-ticket prefill counts as the starting point.
export function computeDraftSnapshot({
  etId,
  name,
  title,
  description,
  status,
  ownerId,
  sunsetAt,
  supersededBy,
  effectiveBreakdownColumns,
  effectiveTags,
  fieldValues,
  metaValues,
  prefilledTicket,
}: {
  etId: string
  name: string
  title: string
  description: string
  status: EventStatus
  ownerId: string
  sunsetAt: string
  supersededBy: string
  effectiveBreakdownColumns: string[]
  effectiveTags: string[]
  fieldValues: Record<string, string>
  metaValues: Record<string, string[]>
  prefilledTicket: { fieldId: string; key: string } | null
}): string {
  return JSON.stringify({
    etId,
    name,
    title,
    description,
    status,
    ownerId,
    sunsetAt,
    supersededBy,
    metricBreakdownColumns: effectiveBreakdownColumns,
    tags: effectiveTags,
    fieldValues: Object.entries(fieldValues).filter(([, v]) => v !== '').sort(),
    metaValues: Object.entries(metaValues)
      .map(([k, values]) => [k, values.filter(v => v !== '')] as const)
      .filter(([k, values]) =>
        values.length > 0
        && !(prefilledTicket?.fieldId === k && values.length === 1 && values[0] === prefilledTicket.key))
      .sort(),
  })
}

export function computeRequiredErrors({
  etId,
  eventTypesCount,
  generatedName,
  name,
  sortedFields,
  namingColumns,
  fieldValues,
}: {
  etId: string
  eventTypesCount: number
  generatedName: GeneratedEventName | null
  name: string
  sortedFields: readonly FieldDefinition[]
  namingColumns: ReadonlySet<string>
  fieldValues: Record<string, string>
}): { requiredErrors: Record<string, string>; missingLabels: string[] } {
  const requiredErrors: Record<string, string> = {}
  const missingLabels: string[] = []
  if (!etId) {
    missingLabels.push('Event type')
    if (eventTypesCount > 0) requiredErrors['form-event-type'] = REQUIRED_MESSAGE
  }
  if (!generatedName && name.trim() === '') {
    missingLabels.push('Name')
    requiredErrors['form-name'] = REQUIRED_MESSAGE
  }
  // A required value the scan rule does not name the event from (those are
  // "Fill field values for" above, which already blocks Save). The server
  // refuses the event without it.
  for (const field of sortedFields) {
    if (fieldRequirement(field, namingColumns) !== 'required') continue
    if ((fieldValues[field.id] ?? '') !== '') continue
    missingLabels.push(field.display_name)
    requiredErrors[`field-${field.id}`] = REQUIRED_MESSAGE
  }
  return { requiredErrors, missingLabels }
}
