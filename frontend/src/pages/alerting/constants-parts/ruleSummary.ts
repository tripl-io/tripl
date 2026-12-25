import type { AlertRule } from "@/types"
import {
  formatCooldown,
  formatCooldownLong,
  ruleHasCountScope,
  type RuleFormState,
} from "./ruleFormModel"

// `include_lifecycle` is optional here: an `AlertRule` or monitor from a server
// that predates the flag (#258) omits it, and every reader treats absent as off.
type RuleScopeFlags = Partial<Pick<RuleFormState, 'include_lifecycle' | 'include_property_drifts'>> & Pick<
  RuleFormState,
  | 'include_project_total'
  | 'include_event_types'
  | 'include_events'
  | 'include_metrics'
  | 'include_schema_drifts'
  | 'include_distribution_drifts'
  | 'include_variable_value_drifts'
  | 'include_release_regressions'
  | 'include_source_freshness'
>

/**
 * The two kinds of signal a rule listens to: volume changes, by the
 * level they are measured at, and the drift detectors. One list feeds the
 * editor's checkboxes, the rule list's condition line and the monitor page's
 * "Watching" chips, so the three cannot name one scope three ways.
 */
export const RULE_SIGNAL_GROUPS: readonly {
  id: 'volume' | 'drift'
  label: string
  hint: string
  scopes: readonly { key: keyof RuleScopeFlags; label: string; short: string; hint: string }[]
}[] = [
  {
    id: 'volume',
    label: 'Volume changes in',
    hint: 'A spike or drop in how often something is tracked.',
    scopes: [
      { key: 'include_project_total', label: 'Project total', short: 'project total', hint: 'Every event in the project, counted together.' },
      { key: 'include_event_types', label: 'Event types', short: 'event types', hint: 'Each event type on its own.' },
      { key: 'include_events', label: 'Events', short: 'events', hint: 'Each event on its own.' },
      { key: 'include_metrics', label: 'Metrics', short: 'metrics', hint: 'Catalog metrics. Project-wide, not tied to a scan.' },
    ],
  },
  {
    id: 'drift',
    label: 'Also alert on',
    hint: 'Changes in what the data looks like, not how much of it there is.',
    scopes: [
      { key: 'include_schema_drifts', label: 'Schema drift', short: 'schema drift', hint: 'A field appears, disappears or changes type.' },
      { key: 'include_distribution_drifts', label: 'Distribution drift', short: 'distribution drift', hint: 'The mix of values in a watched column shifts.' },
      { key: 'include_variable_value_drifts', label: 'Value drift', short: 'value drift', hint: 'A property takes a value outside its documented list.' },
      { key: 'include_property_drifts', label: 'Property drift', short: 'property drift', hint: "An event carries a property its list does not name, a required property goes missing, or a property's values stop matching its type. One alert per drift." },
      { key: 'include_release_regressions', label: 'Release regressions', short: 'release regressions', hint: 'A new app version tracks less than the one before.' },
      { key: 'include_source_freshness', label: 'Source freshness', short: 'source freshness', hint: "A scan's newest data is later than its interval allows, or the scan stopped running. One alert per delay; drop signals are held meanwhile. Needs Drops under Notify on." },
      { key: 'include_lifecycle', label: 'Lifecycle', short: 'lifecycle', hint: 'A deprecated event still receives data after its sunset date, or its successor has received nothing for 7 days. One alert per finding, checked daily.' },
    ],
  },
]

/** The scopes a rule has switched on, by group, in the words the editor uses. */
export function ruleSignalLabels(rule: RuleScopeFlags): { volume: string[]; drift: string[] } {
  const pick = (id: 'volume' | 'drift') =>
    RULE_SIGNAL_GROUPS.find(group => group.id === id)!.scopes
      .filter(scope => rule[scope.key])
      .map(scope => scope.label)
  return { volume: pick('volume'), drift: pick('drift') }
}

/** "Spikes & drops", "Spikes", "Drops" — or null when neither is on. */
export function directionPhrase(rule: Pick<RuleFormState, 'notify_on_spike' | 'notify_on_drop'>): string | null {
  if (rule.notify_on_spike && rule.notify_on_drop) return 'Spikes & drops'
  if (rule.notify_on_spike) return 'Spikes'
  if (rule.notify_on_drop) return 'Drops'
  return null
}

/**
 * The rule list's condition as a sentence: "Spikes & drops
 * ≥ 30% · 1d cooldown", and on a second line what it watches — so a rule that
 * only watches metrics no longer reads exactly like every other rule.
 *
 * Only what the rule actually applies is listed. A rule with no volume scope
 * ignores direction and thresholds (the editor hides them), so it reads
 * "Every finding"; a rule whose destination sends on a schedule never applies
 * its cooldown, so the schedule replaces it. Listing the stored-but-ignored
 * values made a drift rule read "Spikes & drops ≥ 30% · 1d cooldown".
 */
export function ruleConditionSummary(
  rule: AlertRule,
  { schedule }: { schedule?: string | null } = {},
): { condition: string; watches: string } {
  const countScoped = ruleHasCountScope(rule)
  const threshold = countScoped
    ? [
        directionPhrase(rule) ?? 'No direction',
        rule.min_percent_delta > 0 ? `≥ ${rule.min_percent_delta}%` : null,
      ].filter(Boolean).join(' ')
    : 'Every finding'
  const labels = ruleSignalLabels(rule)
  const scopes = [...labels.volume, ...labels.drift]
  const watches = [
    scopes.length > 0 ? scopes.join(', ') : 'No signals',
    rule.filters.length > 0 ? countFilters(rule.filters.length) : null,
  ].filter(Boolean).join(' · ')
  return {
    condition: [
      threshold,
      countScoped && rule.confirm_hourly_anomalies ? 'Confirm noisy hourly counts' : null,
      schedule ? `Digest: ${schedule}` : `${formatCooldown(rule.cooldown_minutes)} cooldown`,
    ].filter(Boolean).join(' · '),
    watches,
  }
}

function countFilters(count: number): string {
  return count === 1 ? '1 filter' : `${count} filters`
}

/** "a", "a or b", "a, b or c". */
function joinOr(items: readonly string[]): string {
  return items.length <= 1 ? (items[0] ?? '') : `${items.slice(0, -1).join(', ')} or ${items[items.length - 1]}`
}

/**
 * One line above the rule editor's footer saying what Create will set up:
 * "Sends to Alerts when project total, event types or events spike or drop
 * by at least 30%, then waits 1 day before alerting on the same scope again."
 *
 * Volume scopes and drift-style scopes are said separately: the first are
 * gated by direction and threshold, the second alert on every finding. Run
 * together, a drift rule read "…lifecycle spikes or drops by at least 30%".
 * A destination on a schedule never applies the cooldown, so its digest
 * cadence is named instead of a wait that does not happen.
 */
export function ruleDraftSummary(
  ruleForm: RuleFormState,
  destination: { name: string; schedule?: string | null } | null,
): string | null {
  if (!destination) return null
  const labels = ruleSignalLabels(ruleForm)
  const volume = labels.volume.map(label => label.toLowerCase())
  // Source freshness only raises on a drop, so without Drops it never fires.
  const drift = labels.drift
    .filter(label => label !== 'Source freshness' || ruleForm.notify_on_drop)
    .map(label => label.toLowerCase())
  const subject = ruleForm.filters.length > 0 ? 'a matching scope' : joinOr(volume)
  // "project total spikes", "event types or events spike": the verb agrees
  // with one subject or several.
  const singular = ruleForm.filters.length > 0 || volume.length === 1
  const [spike, drop] = singular ? ['spikes', 'drops'] : ['spike', 'drop']
  const verb = ruleForm.notify_on_spike && ruleForm.notify_on_drop
    ? `${spike} or ${drop}`
    : ruleForm.notify_on_spike ? spike : ruleForm.notify_on_drop ? drop : null
  const parts: string[] = []
  if (volume.length > 0 && verb) {
    const percent = Number(ruleForm.min_percent_delta.trim())
    const threshold = ruleForm.min_percent_delta.trim() !== '' && Number.isFinite(percent) && percent > 0
      ? ` by at least ${percent}%`
      : ''
    parts.push(`when ${subject} ${verb}${threshold}`)
  }
  if (drift.length > 0) parts.push(`on every ${joinOr(drift)} finding`)
  if (parts.length === 0) return null
  const cooldown = Number(ruleForm.cooldown_minutes.trim())
  const cadence = destination.schedule
    ? `, collected into a digest (${destination.schedule})`
    : Number.isInteger(cooldown) && cooldown >= 1
      ? `, then waits ${formatCooldownLong(cooldown)} before alerting on the same scope again`
      : ''
  return `Sends to ${destination.name} ${parts.join(', and ')}${cadence}.`
}

export function scopeSummary(rule: AlertRule) {
  return [
    rule.include_project_total ? 'total' : null,
    rule.include_event_types ? 'groups' : null,
    rule.include_events ? 'events' : null,
    rule.include_schema_drifts ? 'schema' : null,
    rule.include_distribution_drifts ? 'distribution' : null,
    rule.include_release_regressions ? 'regressions' : null,
    rule.include_variable_value_drifts ? 'value drift' : null,
    rule.include_metrics ? 'metrics' : null,
    rule.include_source_freshness ? 'freshness' : null,
    rule.include_lifecycle ? 'lifecycle' : null,
    rule.include_property_drifts ? 'property drift' : null,
  ].filter(Boolean).join(', ')
}

export function directionSummary(rule: AlertRule) {
  return [
    rule.notify_on_spike ? 'up' : null,
    rule.notify_on_drop ? 'down' : null,
  ].filter(Boolean).join(' / ')
}
