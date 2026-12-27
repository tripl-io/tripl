import type { AlertDestinationType, AlertMessageFormat } from "@/types"

export {
  FORMAT_HELP,
  MESSAGE_FORMAT_OPTIONS,
  NOTE_BUDGET_WARNING_AT,
  findTemplateVariableToken,
  messageFormatForDestination,
  noteBudgetLabel,
  unknownTemplateVariables,
} from "./constants-parts/templateConstants"
export {
  ALL_SCANS_OPTION,
  COOLDOWN_UNITS,
  DEFAULT_RULE_MIN_PERCENT_DELTA,
  DETECTION_OFF_MESSAGE,
  DIRECTION_VALUE_OPTIONS,
  FILTER_FIELD_OPTIONS,
  FILTER_OPERATOR_OPTIONS,
  defaultRuleForm,
  formatCooldown,
  formatCooldownLong,
  hasRuleFormProblems,
  isSingleValueOperator,
  joinCooldown,
  makeFilterUid,
  ruleFormProblems,
  ruleFormToPayload,
  ruleFormToUpdatePayload,
  ruleHasCountScope,
  ruleToForm,
  splitCooldown,
  withMessageFormat,
  type CooldownUnit,
  type RuleFilterDraft,
  type RuleFormProblems,
  type RuleFormState,
  type RuleNumericField,
} from "./constants-parts/ruleFormModel"
export {
  RULE_SIGNAL_GROUPS,
  directionPhrase,
  directionSummary,
  ruleConditionSummary,
  ruleDraftSummary,
  ruleSignalLabels,
  scopeSummary,
} from "./constants-parts/ruleSummary"

// User-selectable channels for creating a real destination. The demo-only
// ``demo_sink`` (a local, non-sendable sink) is intentionally excluded here — it
// is created by the demo seeder, never through this create UI.
export type DestinationChannel =
  | 'slack'
  | 'telegram'
  | 'webhook'
  | 'email'
  | 'jira'
  | 'linear'
  | 'pagerduty'
  | 'teams'

// The four severities the PagerDuty Events API v2 accepts, in its order.
// `error` is the default the backend stores when none is chosen.
export const PAGERDUTY_SEVERITIES = ['critical', 'error', 'warning', 'info'] as const
export const DEFAULT_PAGERDUTY_SEVERITY = 'error'

export type DestinationFormState = {
  // Any existing destination's type when editing (incl. the read-only
  // ``demo_sink``); the create flow only ever sets a ``DestinationChannel``.
  type: AlertDestinationType
  name: string
  enabled: boolean
  webhook_url: string
  bot_token: string
  chat_id: string
  target_url: string
  webhook_header_name: string
  webhook_header_value: string
  email_recipients: string
  email_from_address: string
  email_subject_template: string
  jira_base_url: string
  jira_auth_email: string
  jira_api_token: string
  jira_project_key: string
  jira_issue_type: string
  linear_api_key: string
  linear_team_id: string
  linear_state_id: string
  linear_label_ids: string
  pagerduty_routing_key: string
  pagerduty_severity: string
  teams_webhook_url: string
  // The cadence as a cron string, or '' for immediate. The form edits it
  // through the presets in ./deliverySchedule; this is the value that ships.
  delivery_schedule_cron: string
  // Whether this destination also gets the weekly plan digest. Only Slack and
  // email destinations are ever sent one.
  weekly_digest_enabled: boolean
  // Whether a merged branch's changelog is posted here. Only Slack and webhook
  // destinations can opt in; off unless the user asks.
  plan_changes_enabled: boolean
}

export const TEMPLATE_VARIABLE_OPTIONS = [
  { name: 'project_name', description: 'Project display name' },
  { name: 'project_slug', description: 'Project slug' },
  { name: 'org_slug', description: 'Organization slug of the project' },
  { name: 'channel', description: 'Destination channel' },
  { name: 'destination_name', description: 'Destination name' },
  { name: 'rule_name', description: 'Rule name' },
  { name: 'scan_name', description: 'Scan name, or "Project-wide" for an alert no scan produced' },
  { name: 'matched_count', description: 'Number of matched alert items' },
  { name: 'items_count', description: 'Alias for matched_count' },
  { name: 'items_text', description: 'Preformatted list of all matched alert items' },
  // Digest-only, and listed because the backend validator already accepts them:
  // an operator writing a custom message template for a destination on a
  // cadence otherwise has no way to learn the three slots the default digest
  // layout is built from.
  {
    name: 'headline',
    description:
      'Digest summary line, e.g. "24 alerts · 7 down, 17 up · worst checkout down 86%". Describes the whole digest even when it takes several messages (digests only)',
  },
  {
    name: 'window_label',
    description:
      'The period a digest covers, in the project timezone, plus a "2/3" marker on the rare digest that needs more than one message (digests only)',
  },
  {
    name: 'ai_explanation_block',
    description:
      'The AI note with its trailing blank line, or empty when there is none (digests only)',
  },
  {
    name: 'footer_line',
    description:
      'What tripl is and what to do, with a leading newline, on chat and email destinations; empty on ticket, paging and webhook destinations',
  },
] as const

export const ITEM_TEMPLATE_VARIABLE_OPTIONS = [
  { name: 'scope_name', description: 'Matched scope name' },
  {
    name: 'summary_sentence',
    description:
      'One plain-English sentence for the item, naming its owners when it has any, e.g. "checkout_open arrived 40% less often than usual between 14:00 and 15:00 (owner: Ann)."',
  },
  { name: 'scope_type', description: 'Matched scope type' },
  { name: 'scope_label', description: 'Matched scope label' },
  { name: 'direction', description: 'Direction: spike or drop' },
  { name: 'direction_label', description: 'Direction: up or down; drift for the drift kinds, which have none' },
  { name: 'direction_arrow', description: 'A single up/down arrow for the direction; a diamond for the drift kinds' },
  {
    name: 'scope_link',
    description:
      'Scope name linked to its incident on formats that support links; the bare name on plain',
  },
  { name: 'actual_count', description: 'Actual count' },
  { name: 'expected_count', description: 'Expected count' },
  {
    name: 'expected_basis',
    description:
      'Says what the expected count was built from, when it is not a plain baseline — e.g. " (adoption-adjusted)" on a release regression. Empty for every other scope.',
  },
  { name: 'absolute_delta', description: 'Absolute delta' },
  // Named here rather than only in the docs because this list is what an
  // operator with a saved custom template reads while editing it: a template
  // written before `percent_delta_label` existed still prints "0.0%" at a zero
  // baseline, and nothing may rewrite it for them.
  { name: 'percent_delta', description: 'Percent delta as a bare number. Prints 0 when there was no baseline, so prefer percent_delta_label unless you need the raw number' },
  { name: 'percent_delta_label', description: 'Percent delta with its "%" sign, or "no baseline" when expected is 0' },
  { name: 'bucket', description: 'Anomaly bucket timestamp' },
  {
    name: 'bucket_label',
    description:
      'The bucket as a short time in the project timezone: "03:00", "Nov 26 03:00" when the digest window covers more than one day, "Nov 26" for a daily bucket. On a digest line covering several buckets it is the peak bucket, the one the numbers come from',
  },
  {
    name: 'span_label',
    description:
      'When the incident ran: in a digest, the latest unbroken run of anomalous buckets with its length, e.g. "14:00–16:00 (3h)"; for a single bucket, and outside a digest, the same text as bucket_label',
  },
  {
    name: 'peak_label',
    description:
      'In a digest line covering more than one bucket: a leading separator and the bucket the numbers come from, e.g. ", peak 15:00"; empty otherwise',
  },
  {
    name: 'episodes_label',
    description:
      'When the scope fired in separate runs inside one digest window: a leading separator and how many, e.g. " · 2 episodes"; empty otherwise. span_label is the latest run',
  },
  {
    name: 'scope_timeline',
    description:
      'In a digest, when the scope both dropped and spiked in the window: its incidents in time order with a leading space, e.g. " ↕ dropped at 03:00, spiked at 14:00", each linked on formats that support links; empty otherwise',
  },
  {
    name: 'recurrence',
    description:
      'When this incident was delivered before: a leading separator and how often since when, e.g. " · recurring: 34 deliveries since Aug 8"; empty for a first delivery',
  },
  { name: 'details_url', description: 'Details URL' },
  { name: 'monitoring_url', description: 'Monitoring URL' },
  { name: 'details_line', description: 'Rendered details line with leading newline when URL exists' },
  { name: 'monitoring_line', description: 'Rendered monitoring line with leading newline when URL exists' },
  { name: 'drift_field', description: 'Drift field name; the property for value and property drift' },
  { name: 'drift_type', description: 'Drift type; for property drift new_property, missing_required or type_change' },
  { name: 'sample_value', description: 'Drift sample value' },
  { name: 'drift_line', description: 'Rendered schema drift line with leading newline when drift context exists' },
  { name: 'sparkline', description: 'ASCII sparkline of recent bucket counts (empty if no history)' },
  { name: 'sparkline_line', description: 'Rendered sparkline with leading newline when history exists' },
  { name: 'top_movers', description: 'Inline summary of top-3 breakdown movers (empty if none)' },
  { name: 'top_movers_line', description: 'Rendered top-movers line with leading newline when movers exist' },
  {
    name: 'attribution',
    description:
      'Why it moved, as stored at detection time: the breakdown value that explains the delta, e.g. "92% of the drop comes from platform = ios (−3,120 of −3,390)", plus a release that crossed the activation gate in the window (empty if none)',
  },
  { name: 'attribution_line', description: 'Rendered attribution line with leading newline when one exists' },
] as const

// MIRRORS backend `alert_templates.DEFAULT_ALERT_MESSAGE_TEMPLATES`, and a
// backend test asserts that: a rule saved with exactly this text is stored as
// "use the default", so a stale copy here would pin every such rule to it.
export const DEFAULT_MESSAGE_TEMPLATES: Record<AlertMessageFormat, string> = {
  plain: [
    '[tripl · ${project_name}] ${matched_count} alerts',
    '',
    '${items_text}',
    '',
    'Rule: ${rule_name} · Scan: ${scan_name} · Sent to ${channel}: ${destination_name}${footer_line}',
  ].join('\n'),
  slack_mrkdwn: [
    '*[tripl · ${project_name}] ${matched_count} alerts*',
    '',
    '${items_text}',
    '',
    'Rule: *${rule_name}* · Scan: `${scan_name}` · Sent to ${channel}: ${destination_name}${footer_line}',
  ].join('\n'),
  telegram_html: [
    '<b>[tripl · ${project_name}] ${matched_count} alerts</b>',
    '',
    '${items_text}',
    '',
    'Rule: <b>${rule_name}</b> · Scan: <code>${scan_name}</code> · Sent to ${channel}: ${destination_name}${footer_line}',
  ].join('\n'),
  telegram_markdownv2: [
    '*tripl · ${project_name}: ${matched_count} alerts*',
    '',
    '${items_text}',
    '',
    'Rule: *${rule_name}* · Scan: `${scan_name}` · Sent to ${channel}: ${destination_name}${footer_line}',
  ].join('\n'),
}

// `${percent_delta_label}` rather than a bare `${percent_delta}%`: the label
// carries its own unit, so it says "no baseline" for an item whose expected
// count is 0 instead of printing the undefined ratio as "0.0%".
//
// MIRRORS backend `alert_templates.DEFAULT_ALERT_ITEMS_TEMPLATES`, character for
// character, and a backend test asserts that. This is not decoration: the rule
// editor PREFILLS its editable textarea from here, so a variable missing below
// is a variable every hand-edited rule silently drops. That is how
// `${expected_basis}` — the qualifier that stops a release regression reading as
// a raw-count comparison — would have been lost, along with `${top_movers_line}`
// and `${sparkline_line}`, which had already drifted out unnoticed.
export const DEFAULT_ITEMS_TEMPLATES: Record<AlertMessageFormat, string> = {
  plain: '- ${summary_sentence}\n  ${scope_label} ${scope_name}: ${direction_label}, actual=${actual_count}, expected=${expected_count}${expected_basis}, delta=${absolute_delta} (${percent_delta_label})${drift_line}${details_line}${monitoring_line}${attribution_line}${top_movers_line}${sparkline_line}',
  slack_mrkdwn: '- ${summary_sentence}\n  ${scope_label} ${scope_name}: ${direction_label}, actual=${actual_count}, expected=${expected_count}${expected_basis}, delta=${absolute_delta} (${percent_delta_label})${drift_line}${details_line}${monitoring_line}${attribution_line}${top_movers_line}${sparkline_line}',
  telegram_html: '- ${summary_sentence}\n  ${scope_label} ${scope_name}: ${direction_label}, actual=${actual_count}, expected=${expected_count}${expected_basis}, delta=${absolute_delta} (${percent_delta_label})${drift_line}${details_line}${monitoring_line}${attribution_line}${top_movers_line}${sparkline_line}',
  telegram_markdownv2: '\\- ${summary_sentence}\n  ${scope_label} ${scope_name}: ${direction_label}, actual\\=${actual_count}, expected\\=${expected_count}${expected_basis}, delta\\=${absolute_delta} \\(${percent_delta_label}\\)${drift_line}${details_line}${monitoring_line}${attribution_line}${top_movers_line}${sparkline_line}',
}

export function defaultDestinationForm(type: DestinationChannel): DestinationFormState {
  return {
    type,
    name: '',
    enabled: true,
    webhook_url: '',
    bot_token: '',
    chat_id: '',
    target_url: '',
    webhook_header_name: '',
    webhook_header_value: '',
    email_recipients: '',
    email_from_address: '',
    email_subject_template: '',
    jira_base_url: '',
    jira_auth_email: '',
    jira_api_token: '',
    jira_project_key: '',
    jira_issue_type: type === 'jira' ? 'Task' : '',
    linear_api_key: '',
    linear_team_id: '',
    linear_state_id: '',
    linear_label_ids: '',
    pagerduty_routing_key: '',
    pagerduty_severity: type === 'pagerduty' ? DEFAULT_PAGERDUTY_SEVERITY : '',
    teams_webhook_url: '',
    delivery_schedule_cron: '',
    weekly_digest_enabled: true,
    plan_changes_enabled: false,
  }
}

export function getDefaultMessageTemplate(messageFormat: AlertMessageFormat): string {
  return DEFAULT_MESSAGE_TEMPLATES[messageFormat]
}

export function getDefaultItemsTemplate(messageFormat: AlertMessageFormat): string {
  return DEFAULT_ITEMS_TEMPLATES[messageFormat]
}

export function normalizeRuleTemplate(value: string | null | undefined): string {
  return (value ?? '').trim()
}

export function isDefaultMessageTemplate(
  value: string | null | undefined,
  messageFormat: AlertMessageFormat,
): boolean {
  return normalizeRuleTemplate(value) === normalizeRuleTemplate(getDefaultMessageTemplate(messageFormat))
}

export function isDefaultItemsTemplate(
  value: string | null | undefined,
  messageFormat: AlertMessageFormat,
): boolean {
  return normalizeRuleTemplate(value) === normalizeRuleTemplate(getDefaultItemsTemplate(messageFormat))
}
