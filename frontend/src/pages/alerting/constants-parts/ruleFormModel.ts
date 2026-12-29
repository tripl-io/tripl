import type {
  AlertMessageFormat,
  AlertRule,
  AlertRuleFilterField,
  AlertRuleFilterOperator,
  AlertRuleFilterPayload,
} from "@/types"
import {
  getDefaultItemsTemplate,
  getDefaultMessageTemplate,
  isDefaultItemsTemplate,
  isDefaultMessageTemplate,
  normalizeRuleTemplate,
} from "../constants"

export type RuleFilterDraft = {
  uid: string
  field: AlertRuleFilterField
  operator: AlertRuleFilterOperator
  values: string[]
}

export type RuleFormState = {
  name: string
  enabled: boolean
  // '' is the "All scans" option — the API wants null there, so
  // `ruleFormToPayload` converts. Radix Select cannot hold an empty value, so
  // the picker itself uses the `ALL_SCANS_OPTION` sentinel.
  scan_config_id: string
  include_project_total: boolean
  include_event_types: boolean
  include_events: boolean
  include_schema_drifts: boolean
  include_distribution_drifts: boolean
  include_release_regressions: boolean
  include_variable_value_drifts: boolean
  include_metrics: boolean
  include_source_freshness: boolean
  include_lifecycle: boolean
  include_property_drifts: boolean
  confirm_hourly_anomalies: boolean
  notify_on_spike: boolean
  notify_on_drop: boolean
  ai_explanation_enabled: boolean
  // Also notify the owners of each affected event type / metric (F07, #260).
  notify_owners: boolean
  // The four numeric settings are held as the TEXT in their inputs and parsed
  // by `ruleFormToPayload`. Holding them as numbers made an emptied
  // box read back as "0" on the next render — the field could not be cleared
  // to retype, and a cleared cooldown shipped as 0, which the API refuses.
  min_percent_delta: string
  min_absolute_delta: string
  min_expected_count: string
  cooldown_minutes: string
  message_template: string
  items_template: string
  message_format: AlertMessageFormat
  filters: RuleFilterDraft[]
}

export const FILTER_FIELD_OPTIONS: { value: AlertRuleFilterField; label: string }[] = [
  { value: 'event_type', label: 'Event type' },
  { value: 'event', label: 'Event' },
  { value: 'direction', label: 'Direction' },
  // A catalog metric, by its definition id. Only catalog-metric signals
  // carry one, so every other signal passes a metric filter through.
  { value: 'metric', label: 'Metric' },
]

// Words, not SQL: a filter row reads as a sentence — "Event type · is one
// of · Checkout started" — where "IN" / "!=" asked a PM to read a query.
export const FILTER_OPERATOR_OPTIONS: { value: AlertRuleFilterOperator; label: string }[] = [
  { value: 'eq', label: 'is' },
  { value: 'ne', label: 'is not' },
  { value: 'in', label: 'is one of' },
  { value: 'not_in', label: 'is not one of' },
]

export const DIRECTION_VALUE_OPTIONS = [
  { value: 'up', label: 'Spike (up)' },
  { value: 'down', label: 'Drop (down)' },
]

export function isSingleValueOperator(operator: AlertRuleFilterOperator) {
  return operator === 'eq' || operator === 'ne'
}

export function makeFilterUid() {
  return `f-${Math.random().toString(36).slice(2, 10)}`
}

// Radix Select rejects an empty string as an item value, so "every scan in the
// project" needs a sentinel in the picker even though the wire value is null.
export const ALL_SCANS_OPTION = 'all'

/**
 * Said wherever project-wide detection is off: on Detection settings
 * and above Alerting's rules, which cannot fire while it is.
 */
export const DETECTION_OFF_MESSAGE =
  'Detection is off for this project. No new signals are raised, so no alert rule can fire.'

/** The percent gate a new rule starts at; see `defaultRuleForm`. */
export const DEFAULT_RULE_MIN_PERCENT_DELTA = 30

export function defaultRuleForm(): RuleFormState {
  return {
    name: '',
    enabled: true,
    scan_config_id: '',
    include_project_total: true,
    include_event_types: true,
    include_events: true,
    include_schema_drifts: false,
    include_distribution_drifts: false,
    include_release_regressions: false,
    include_variable_value_drifts: false,
    include_metrics: false,
    // Off by default like the drift kinds: an opt-in "data is late" alert
    // (F16, #269), not a change to what an existing kind of rule sends.
    include_source_freshness: false,
    // Opt-in too: lifecycle findings (#258) are a new kind of alert, not a
    // change to what an existing rule sends.
    include_lifecycle: false,
    // Opt-in like the other drift kinds (F23, #306).
    include_property_drifts: false,
    confirm_hourly_anomalies: false,
    notify_on_spike: true,
    notify_on_drop: true,
    ai_explanation_enabled: false,
    // Opt-in: a rule keeps sending to its destination only, as before (F07).
    notify_owners: false,
    // 30, not the server's old 100. The gate is
    // |actual − expected| / expected × 100, so a DROP can reach at most 100% —
    // and only when volume falls to zero. At 100 the obvious "tell me when X
    // drops" rule ignored a 50% or a 90% fall. 30% is a move worth hearing
    // about in either direction; the backend default is the same
    // (DEFAULT_MIN_PERCENT_DELTA = 30 in backend/src/tripl/models/alert_rule.py).
    min_percent_delta: String(DEFAULT_RULE_MIN_PERCENT_DELTA),
    min_absolute_delta: '0',
    min_expected_count: '0',
    cooldown_minutes: '1440',
    message_template: getDefaultMessageTemplate('plain'),
    items_template: getDefaultItemsTemplate('plain'),
    message_format: 'plain',
    filters: [],
  }
}

export function ruleToForm(rule: AlertRule): RuleFormState {
  return {
    name: rule.name,
    enabled: rule.enabled,
    scan_config_id: rule.scan_config_id ?? '',
    include_project_total: rule.include_project_total,
    include_event_types: rule.include_event_types,
    include_events: rule.include_events,
    include_schema_drifts: rule.include_schema_drifts,
    include_distribution_drifts: rule.include_distribution_drifts,
    include_release_regressions: rule.include_release_regressions,
    include_variable_value_drifts: rule.include_variable_value_drifts,
    include_metrics: rule.include_metrics,
    // `?? false`: a rule from a server that predates the flag reads as off.
    include_source_freshness: rule.include_source_freshness ?? false,
    include_lifecycle: rule.include_lifecycle ?? false,
    include_property_drifts: rule.include_property_drifts ?? false,
    confirm_hourly_anomalies: rule.confirm_hourly_anomalies ?? false,
    notify_on_spike: rule.notify_on_spike,
    notify_on_drop: rule.notify_on_drop,
    ai_explanation_enabled: rule.ai_explanation_enabled,
    // `?? false`: a rule from a server that predates owner routing reads as off.
    notify_owners: rule.notify_owners ?? false,
    min_percent_delta: String(rule.min_percent_delta),
    min_absolute_delta: String(rule.min_absolute_delta),
    min_expected_count: String(rule.min_expected_count),
    cooldown_minutes: String(rule.cooldown_minutes),
    message_template: rule.message_template ?? getDefaultMessageTemplate(rule.message_format),
    items_template: rule.items_template ?? getDefaultItemsTemplate(rule.message_format),
    message_format: rule.message_format,
    filters: rule.filters.map(filter => ({
      uid: filter.id,
      field: filter.field,
      operator: filter.operator,
      values: [...(filter.values ?? [])],
    })),
  }
}

/**
 * The payload for saving an existing rule. `enabled` belongs to the row switch
 * alone: the form's copy dates from when it opened, and sending it would switch
 * a rule a colleague has since turned off back on.
 */
export function ruleFormToUpdatePayload(ruleForm: RuleFormState) {
  const { enabled: _enabled, ...payload } = ruleFormToPayload(ruleForm)
  void _enabled
  return payload
}

export function ruleFormToPayload(ruleForm: RuleFormState) {
  const normalizedTemplate = normalizeRuleTemplate(ruleForm.message_template)
  const normalizedItemsTemplate = normalizeRuleTemplate(ruleForm.items_template)
  // Every row goes on the wire, an empty one included. Dropping a row with no
  // values used to save the rule WITHOUT the filter the form still showed, so
  // it matched everything. `ruleFormProblems` refuses the submit
  // instead, naming the row; should a caller skip it, the API's own "Filter
  // must have at least one value" is the right answer, not a broader rule.
  const filters: AlertRuleFilterPayload[] = ruleForm.filters.map(filter => ({
    field: filter.field,
    operator: filter.operator,
    values: isSingleValueOperator(filter.operator)
      ? filter.values.slice(0, 1)
      : filter.values,
  }))
  const { filters: _ignored, ...rest } = ruleForm
  void _ignored
  return {
    ...rest,
    min_percent_delta: Number(ruleForm.min_percent_delta.trim()),
    min_absolute_delta: Number(ruleForm.min_absolute_delta.trim()),
    min_expected_count: Number(ruleForm.min_expected_count.trim()),
    cooldown_minutes: Number(ruleForm.cooldown_minutes.trim()),
    // Explicit null, never omitted: PATCH distinguishes "not mentioned" from
    // "widen this rule back to the whole project".
    scan_config_id: ruleForm.scan_config_id || null,
    filters,
    message_template:
      !normalizedTemplate || isDefaultMessageTemplate(normalizedTemplate, ruleForm.message_format)
        ? null
        : normalizedTemplate,
    items_template:
      !normalizedItemsTemplate || isDefaultItemsTemplate(normalizedItemsTemplate, ruleForm.message_format)
        ? null
        : normalizedItemsTemplate,
  }
}

/** The rule setting a numeric input edits. */
export type RuleNumericField =
  | 'min_percent_delta'
  | 'min_absolute_delta'
  | 'min_expected_count'
  | 'cooldown_minutes'

/**
 * Why the rule form cannot be saved as it stands, per field.
 *
 * Each of these used to reach the API and come back as a raw 422 at the bottom
 * of the dialog — or, worse, not reach it at all and save something else: an
 * emptied cooldown shipped as 0, a filter row with no values was
 * dropped so the rule matched everything, and a rule with no scope or
 * no direction saved and could never fire. The bounds mirror
 * `AlertRuleBase` (backend schemas/alerting.py): the three thresholds are
 * `ge=0` floats and the cooldown an `int` with `ge=1`.
 */
export interface RuleFormProblems {
  numeric: Partial<Record<RuleNumericField, string>>
  scopes: string | null
  direction: string | null
  /** Keyed by the filter row's `uid`. */
  filters: Record<string, string>
}

const SCOPE_KEYS = [
  'include_project_total',
  'include_event_types',
  'include_events',
  'include_schema_drifts',
  'include_distribution_drifts',
  'include_release_regressions',
  'include_variable_value_drifts',
  'include_metrics',
  'include_source_freshness',
  'include_lifecycle',
  'include_property_drifts',
] as const satisfies readonly (keyof RuleFormState)[]

/**
 * The signal kinds Spikes/Drops, the count thresholds and the confirmation
 * switch act on. Drift families, release regressions, source freshness and
 * lifecycle findings bypass all of them (backend alerting_matching), so a rule
 * made only of those has nothing for these controls to change.
 */
const COUNT_SCOPE_KEYS = [
  'include_project_total',
  'include_event_types',
  'include_events',
  'include_metrics',
] as const satisfies readonly (keyof RuleFormState)[]

export function ruleHasCountScope(ruleForm: Pick<RuleFormState, typeof COUNT_SCOPE_KEYS[number]>): boolean {
  return COUNT_SCOPE_KEYS.some(key => ruleForm[key])
}

function numberProblem(text: string, { integer, min }: { integer: boolean; min: number }): string | null {
  const trimmed = text.trim()
  if (trimmed === '') return 'Enter a number.'
  const value = Number(trimmed)
  if (!Number.isFinite(value)) return 'Enter a number.'
  if (integer && !Number.isInteger(value)) return 'Enter a whole number of minutes (or pick a larger unit).'
  if (value < min) return min === 0 ? 'Enter 0 or more.' : `Enter ${min} or more.`
  return null
}

export function ruleFormProblems(ruleForm: RuleFormState): RuleFormProblems {
  const numeric: RuleFormProblems['numeric'] = {}
  const cooldown = numberProblem(ruleForm.cooldown_minutes, { integer: true, min: 1 })
  if (cooldown) numeric.cooldown_minutes = cooldown
  for (const field of ['min_percent_delta', 'min_absolute_delta', 'min_expected_count'] as const) {
    const problem = numberProblem(ruleForm[field], { integer: false, min: 0 })
    if (problem) numeric[field] = problem
  }
  const filters: Record<string, string> = {}
  for (const filter of ruleForm.filters) {
    if (filter.values.length === 0) {
      filters[filter.uid] = 'Pick at least one value, or remove this filter.'
    }
  }
  return {
    numeric,
    scopes: SCOPE_KEYS.some(key => ruleForm[key])
      ? null
      : 'Pick at least one signal kind — a rule with none can never fire.',
    direction: ruleForm.notify_on_spike || ruleForm.notify_on_drop
      ? null
      : 'Pick at least one direction — a rule with none can never fire.',
    filters,
  }
}

export function hasRuleFormProblems(problems: RuleFormProblems): boolean {
  return (
    Object.keys(problems.numeric).length > 0
    || problems.scopes !== null
    || problems.direction !== null
    || Object.keys(problems.filters).length > 0
  )
}

/**
 * Switch a rule draft to another message format, carrying the templates along
 * when they are still the defaults of the format being left (a hand-edited
 * template is the operator's and is kept as written).
 */
export function withMessageFormat(
  ruleForm: RuleFormState,
  messageFormat: AlertMessageFormat,
): RuleFormState {
  if (messageFormat === ruleForm.message_format) return ruleForm
  const shouldResetTemplate =
    !normalizeRuleTemplate(ruleForm.message_template)
    || isDefaultMessageTemplate(ruleForm.message_template, ruleForm.message_format)
  const shouldResetItemsTemplate =
    !normalizeRuleTemplate(ruleForm.items_template)
    || isDefaultItemsTemplate(ruleForm.items_template, ruleForm.message_format)
  return {
    ...ruleForm,
    message_format: messageFormat,
    message_template: shouldResetTemplate
      ? getDefaultMessageTemplate(messageFormat)
      : ruleForm.message_template,
    items_template: shouldResetItemsTemplate
      ? getDefaultItemsTemplate(messageFormat)
      : ruleForm.items_template,
  }
}

export function formatCooldown(minutes: number) {
  if (minutes % 1440 === 0) return `${minutes / 1440}d`
  if (minutes % 60 === 0) return `${minutes / 60}h`
  return `${minutes}m`
}

/** "1 day", "6 hours", "45 minutes" — the cooldown in words, for sentences. */
export function formatCooldownLong(minutes: number): string {
  const unit = COOLDOWN_UNITS.find(option => minutes > 0 && minutes % option.minutes === 0)
    ?? COOLDOWN_UNITS[COOLDOWN_UNITS.length - 1]!
  const amount = minutes / unit.minutes
  return `${amount} ${amount === 1 ? unit.singular : unit.value}`
}

export type CooldownUnit = 'days' | 'hours' | 'minutes'

/** Largest first: `splitCooldown` picks the largest unit that divides evenly. */
export const COOLDOWN_UNITS: readonly {
  value: CooldownUnit
  singular: string
  minutes: number
}[] = [
  { value: 'days', singular: 'day', minutes: 1440 },
  { value: 'hours', singular: 'hour', minutes: 60 },
  { value: 'minutes', singular: 'minute', minutes: 1 },
]

/**
 * The cooldown as the editor shows it: an amount and a unit, instead of the
 * raw "1440" the API stores. The form keeps `cooldown_minutes` as the
 * text that ships, so these two must round-trip: `joinCooldown(splitCooldown(x))`
 * is `x` for every string, a half-typed or invalid one included — the dialog
 * re-derives its amount/unit pair whenever the two disagree, and a pair that
 * did not round-trip would re-derive forever.
 */
export function splitCooldown(minutesText: string): { amount: string; unit: CooldownUnit } {
  // Only a canonical positive integer is converted; anything else ('', '0',
  // ' 45 ', '1.5', 'abc') stays verbatim in minutes, where joining is identity.
  if (!/^[1-9]\d*$/.test(minutesText)) return { amount: minutesText, unit: 'minutes' }
  const minutes = Number(minutesText)
  const unit = COOLDOWN_UNITS.find(option => minutes % option.minutes === 0)!
  return { amount: String(minutes / unit.minutes), unit: unit.value }
}

export function joinCooldown(amount: string, unit: CooldownUnit): string {
  if (unit === 'minutes') return amount
  const trimmed = amount.trim()
  const value = Number(trimmed)
  // Left as typed when it is not a number: `ruleFormProblems` names it.
  if (trimmed === '' || !Number.isFinite(value)) return amount
  const factor = COOLDOWN_UNITS.find(option => option.value === unit)!.minutes
  return String(Math.round(value * factor * 1000) / 1000)
}
