import type { PropertyDrift, PropertyDriftKind, PropertyDriftNestedChange } from '@/api/propertyDrifts'

/**
 * Words for property drift (F23, #306), shared by the event page's list and the
 * Properties page's roster. The alert message says the same things
 * (`alert_templates._PROPERTY_DRIFT_KIND_LABELS`), so a reader who followed an
 * alert here finds the headline it quoted.
 */
export const PROPERTY_DRIFT_KIND_LABEL: Record<PropertyDriftKind, string> = {
  missing_required: 'Missing required property',
  type_change: 'Property type changed',
  new_property: 'New property',
}

/**
 * Most serious first: a required property going missing and a type change
 * break the event's consumers; a new property is the plan behind the data.
 */
const KIND_ORDER: Record<PropertyDriftKind, number> = {
  missing_required: 0,
  type_change: 1,
  new_property: 2,
}

export function sortPropertyDrifts(drifts: readonly PropertyDrift[]): PropertyDrift[] {
  return [...drifts].sort(
    (a, b) =>
      KIND_ORDER[a.kind] - KIND_ORDER[b.kind]
      || a.variable_name.localeCompare(b.variable_name)
      || (a.event_name ?? '').localeCompare(b.event_name ?? ''),
  )
}

function percent(rate: number | undefined): string {
  const value = Math.round((rate ?? 0) * 1000) / 10
  return `${Number.isInteger(value) ? value.toFixed(0) : value.toFixed(1)}%`
}

const NESTED_KEYS_NAMED = 3

/**
 * The nested changes of a drift; none for a plain type change and for old rows.
 * Leftover changes on a row whose latest scan saw another type than json do not
 * count: that row is a retype, and Accept would not write a schema for it.
 */
export function nestedChangesOf(drift: PropertyDrift): PropertyDriftNestedChange[] {
  if (drift.detail.observed_type !== 'json') return []
  return drift.detail.nested_changes ?? []
}

/** A list in words: "a", "a and b", "a, b and c". */
export function joinWords(items: readonly string[]): string {
  if (items.length <= 1) return items.join('')
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`
}

/**
 * The types the scans saw, named all together when more than one; else the one
 * observed type. The declared type is never named among them.
 */
function observedTypesWords(drift: PropertyDrift): string | undefined {
  const { expected_type: expected, observed_type: latest, observed_types: seen = [] } = drift.detail
  const types = seen.length > 1 ? seen : latest ? [latest] : []
  const others = types.filter(type => type !== expected)
  if (others.length > 0) return joinWords(others)
  // A mixed array is sampled as `json`: its schema says it is an array.
  const kind = drift.detail.observed_schema?.type
  return typeof kind === 'string' ? kind : latest
}

/**
 * One changed key in words: "seats new", "plan_id missing though required",
 * "price number→string". An empty path is the value itself: "(value)". The
 * alert prints the same words.
 */
export function describeNestedChange(change: PropertyDriftNestedChange): string {
  const key = change.path || '(value)'
  switch (change.change) {
    case 'new_key':
      return `${key} new`
    case 'missing_required':
      return `${key} missing though required`
    case 'type_change':
      return change.expected_type && change.observed_type
        ? `${key} ${change.expected_type}→${change.observed_type}`
        : `${key} changed type`
  }
}

/** " in 3 of 7 scans" for a drift that only some scans saw; empty otherwise. */
export function intermittentSuffix(drift: PropertyDrift): string {
  const { scans_checked: checked, scans_disagreed: disagreed } = drift.detail
  if (checked === undefined || disagreed === undefined) return ''
  return disagreed > 0 && disagreed < checked ? ` in ${disagreed} of ${checked} scans` : ''
}

/**
 * The changed keys of a nested drift, at most three named, with the rest
 * counted: "keys changed: seats new, price number→string (+2 more)".
 * Empty when the drift has no nested changes.
 */
export function describeNestedChanges(drift: PropertyDrift): string {
  const changes = nestedChangesOf(drift)
  if (changes.length === 0) return ''
  const named = changes.slice(0, NESTED_KEYS_NAMED).map(describeNestedChange).join(', ')
  const more = changes.length - NESTED_KEYS_NAMED
  return `keys changed: ${named}${more > 0 ? ` (+${more} more)` : ''}`
}

/** What the scan saw, in one sentence. */
export function describePropertyDrift(drift: PropertyDrift): string {
  const { detail } = drift
  switch (drift.kind) {
    case 'missing_required':
      if (!detail.presence_rate) return 'Required, but absent from every row the scan read.'
      return `Required, but carried on ${percent(detail.presence_rate)} of rows (threshold ${percent(detail.threshold)}).`
    case 'type_change': {
      // The list under the sentence names every key; here only how many.
      const count = nestedChangesOf(drift).length
      if (count > 0) return `Sampled objects differ from the schema in ${count} ${count === 1 ? 'key' : 'keys'}${intermittentSuffix(drift)}.`
      const saw = (detail.observed_types ?? []).length > 1 && detail.scans_checked !== 1 ? 'scans saw' : 'the scan saw'
      return `Typed ${detail.expected_type ?? '?'}, but ${saw} ${observedTypesWords(drift) ?? '?'} values${intermittentSuffix(drift)}.`
    }
    case 'new_property':
      return `Carried on ${percent(detail.presence_rate)} of rows, but not on the event's property list.`
  }
}

/** The one-line headline of a type change, for lists that name the property alone. */
export function typeChangeSentence(drift: PropertyDrift): string {
  const keys = describeNestedChanges(drift)
  const suffix = intermittentSuffix(drift)
  if (keys) return `Property ${drift.variable_name}: ${keys}${suffix}`
  const from = drift.detail.expected_type
  const to = observedTypesWords(drift)
  return from && to
    ? `Property ${drift.variable_name} changed type from ${from} to ${to}${suffix}`
    : `Property ${drift.variable_name} changed type${suffix}`
}

/**
 * The observed types a property type admits besides its own. Mirrors the
 * backend's `_ALSO_ADMITS` (`core/property_schema.py`), which refuses the
 * Accept this disables.
 */
const ALSO_ADMITS: Partial<Record<string, readonly string[]>> = {
  string: ['date', 'datetime'],
  datetime: ['date'],
  json: ['string_array', 'number_array'],
}

/**
 * The type Accept writes for a type change: the latest observed one, or, when
 * the scans saw several, the one that admits them all. `null` when none does.
 */
function retypeTarget(drift: PropertyDrift): string | undefined | null {
  const types = drift.detail.observed_types ?? []
  if (types.length < 2) return drift.detail.observed_type
  // An observed type first; `json` is the only one that admits types unseen beside it.
  return [...types, 'json'].find(candidate =>
    types.every(type => type === candidate || ALSO_ADMITS[candidate]?.includes(type)),
  ) ?? null
}

/** Why Accept is disabled on this drift; `null` when it is not. */
export function acceptBlockedReason(drift: PropertyDrift): string | null {
  if (drift.kind !== 'type_change' || retypeTarget(drift) !== null) return null
  const types = (drift.detail.observed_types ?? []).join(', ')
  return `The warehouse sends this property as more than one type (${types}), so no single type can be accepted. Dismiss it as a false positive or exclude the property from scans.`
}

/** What "Accept" changes in the plan, as the button says it. */
export function acceptLabel(drift: PropertyDrift): string {
  switch (drift.kind) {
    case 'missing_required':
      return 'Make optional'
    case 'type_change': {
      // A nested change (latest scan saw json) writes the merged schema, not one new type.
      if (nestedChangesOf(drift).length > 0) return 'Update schema'
      const target = retypeTarget(drift)
      return target ? `Retype to ${target}` : 'Retype'
    }
    case 'new_property':
      return 'Add to list'
  }
}

/** Active as the backend counts it: open, or snoozed until a past instant. */
export function isActivePropertyDrift(drift: PropertyDrift, now: number = Date.now()): boolean {
  if (drift.status === 'open') return true
  if (drift.status !== 'snoozed') return false
  return drift.snoozed_until === null || Date.parse(drift.snoozed_until) <= now
}
