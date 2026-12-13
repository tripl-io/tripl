import type { alertingApi } from '@/api/alerting'
import { urlOriginChanged } from '@/lib/urlOrigin'
import type { AlertDestination, AlertDestinationDraftTestRequest, AlertDestinationType } from '@/types'

import { DEFAULT_PAGERDUTY_SEVERITY, type DestinationFormState } from './constants'

export type CreateDestinationBody = Parameters<typeof alertingApi.createDestination>[1]
export type UpdateDestinationBody = Parameters<typeof alertingApi.updateDestination>[2]

/**
 * The widths the API enforces (`AlertDestinationCreate` / `…Update` in backend
 * schemas/alerting.py), mirrored onto the inputs as `maxLength` so an over-long
 * value stops at the keyboard instead of failing late as a raw 422.
 */
export const DESTINATION_FIELD_MAX_LENGTH = {
  name: 255,
  chat_id: 255,
  webhook_header_name: 255,
  email_from_address: 255,
  email_subject_template: 500,
  jira_base_url: 255,
  jira_auth_email: 255,
  jira_project_key: 64,
  jira_issue_type: 64,
  linear_team_id: 64,
  linear_state_id: 64,
  linear_label_ids: 1024,
  pagerduty_routing_key: 64,
} as const satisfies Partial<Record<keyof DestinationFormState, number>>

/** Whether a destination of this type is sent the weekly plan digest at all. */
export function receivesWeeklyDigest(type: AlertDestinationType): boolean {
  return type === 'slack' || type === 'email'
}

/** Whether a destination of this type can opt in to the plan change feed. */
export function receivesPlanChanges(type: AlertDestinationType): boolean {
  return type === 'slack' || type === 'webhook'
}

/** The form a stored destination opens the edit dialog with. Secrets start empty: they are write-only. */
export function destinationToForm(destination: AlertDestination): DestinationFormState {
  return {
    type: destination.type,
    name: destination.name,
    enabled: destination.enabled,
    webhook_url: '',
    bot_token: '',
    chat_id: destination.chat_id ?? '',
    target_url: '',
    webhook_header_name: destination.webhook_header_name ?? '',
    webhook_header_value: '',
    email_recipients: destination.email_recipients ?? '',
    email_from_address: destination.email_from_address ?? '',
    email_subject_template: destination.email_subject_template ?? '',
    jira_base_url: destination.jira_base_url ?? '',
    jira_auth_email: destination.jira_auth_email ?? '',
    jira_api_token: '',
    jira_project_key: destination.jira_project_key ?? '',
    jira_issue_type: destination.jira_issue_type ?? 'Task',
    linear_api_key: '',
    linear_team_id: destination.linear_team_id ?? '',
    linear_state_id: destination.linear_state_id ?? '',
    linear_label_ids: destination.linear_label_ids ?? '',
    pagerduty_routing_key: '',
    pagerduty_severity:
      destination.type === 'pagerduty' ? destination.pagerduty_severity ?? DEFAULT_PAGERDUTY_SEVERITY : '',
    teams_webhook_url: '',
    delivery_schedule_cron: destination.delivery_schedule_cron ?? '',
    weekly_digest_enabled: destination.weekly_digest_enabled,
    plan_changes_enabled: destination.plan_changes_enabled,
  }
}

/** '' is the form's "nothing typed"; on the wire that is an absent key. */
function typed(value: string): string | undefined {
  return value === '' ? undefined : value
}

/** '' is the form's "clear it"; on the wire an optional column clears with null. */
function orNull(value: string): string | null {
  return value === '' ? null : value
}

/**
 * The request body a destination dialog submits.
 *
 * ONE function for both requests, so create and update cannot disagree about
 * which fields go on the wire. Create used to spread the whole form —
 * every channel's empty strings, `chat_id: ''` among them — and the API's
 * `normalize_chat_id` is not gated on the type, so every channel but Telegram
 * failed with "Telegram chat_id is required". Only the selected
 * channel's keys are sent now.
 *
 * The two modes still differ where the API does:
 *  - a secret left empty on EDIT means "keep the stored one" and is omitted;
 *  - an optional column emptied on edit is sent as null, which clears it;
 *  - a required non-secret field (Jira base URL, Linear team…) is always sent
 *    as typed — the dialog keeps those `required`, so emptying one is refused
 *    at the form rather than silently keeping the old value.
 *
 * `removeWebhookHeader` sends both halves of the webhook's secret header as
 * null.
 */
export function destinationFormToPayload(
  form: DestinationFormState,
  existing: null,
  options?: { removeWebhookHeader?: boolean },
): CreateDestinationBody
export function destinationFormToPayload(
  form: DestinationFormState,
  existing: AlertDestination,
  options?: { removeWebhookHeader?: boolean },
): UpdateDestinationBody
export function destinationFormToPayload(
  form: DestinationFormState,
  existing: AlertDestination | null,
  { removeWebhookHeader = false }: { removeWebhookHeader?: boolean } = {},
): CreateDestinationBody | UpdateDestinationBody {
  const common = {
    name: form.name,
    enabled: form.enabled,
    // '' is the form's way of saying immediate; the API wants null.
    delivery_schedule_cron: form.delivery_schedule_cron || null,
    // Only Slack and email destinations are sent the weekly digest, so only
    // they carry its switch.
    ...(receivesWeeklyDigest(form.type) ? { weekly_digest_enabled: form.weekly_digest_enabled } : {}),
    // Slack and webhook destinations can opt in to plan changes. A new
    // destination is opted out already, so only an opt-in is sent on create;
    // an edit always sends it, so the opt-in can be withdrawn.
    ...(receivesPlanChanges(form.type) && (existing !== null || form.plan_changes_enabled)
      ? { plan_changes_enabled: form.plan_changes_enabled }
      : {}),
  }
  const channel = channelFields(form, existing, removeWebhookHeader)
  if (existing) return { ...common, ...channel }
  const { type } = form
  // The demo-only ``demo_sink`` is created by the seeder, never here — so the
  // create payload always carries a real channel. Narrowed rather than cast.
  if (type === 'demo_sink') {
    throw new Error('The local demo sink cannot be created from the UI')
  }
  return { ...common, type, ...channel }
}

/**
 * The body of the dialog's "Send test": what Create or Save would send
 * for the channel, plus the channel itself and, when editing, the destination
 * whose stored secrets fill the ones the form leaves blank.
 *
 * The channel fields come from the same `channelFields` the save does, so a
 * test and the save it precedes cannot read the form two ways.
 */
export function destinationFormToTestBody(
  form: DestinationFormState,
  existing: AlertDestination | null,
  { removeWebhookHeader = false }: { removeWebhookHeader?: boolean } = {},
): AlertDestinationDraftTestRequest {
  return {
    destination_id: existing?.id ?? null,
    type: form.type,
    name: form.name.trim() || null,
    ...channelFields(form, existing, removeWebhookHeader),
  }
}

function channelFields(
  form: DestinationFormState,
  existing: AlertDestination | null,
  removeWebhookHeader: boolean,
): Omit<
  UpdateDestinationBody,
  'name' | 'enabled' | 'delivery_schedule_cron' | 'weekly_digest_enabled' | 'plan_changes_enabled'
> {
  const editing = existing !== null
  switch (form.type) {
    case 'slack':
      return { webhook_url: typed(form.webhook_url) }
    case 'telegram':
      return { bot_token: typed(form.bot_token), chat_id: form.chat_id }
    case 'webhook':
      if (removeWebhookHeader) {
        return { target_url: typed(form.target_url), webhook_header_name: null, webhook_header_value: null }
      }
      return {
        target_url: typed(form.target_url),
        // Create: absent unless both are typed (the pair check refuses one
        // alone). Edit: the name as shown — an unchanged name with an empty
        // value keeps the stored secret.
        webhook_header_name: editing ? orNull(form.webhook_header_name) : typed(form.webhook_header_name),
        webhook_header_value: typed(form.webhook_header_value),
      }
    case 'email':
      return {
        email_recipients: form.email_recipients,
        email_from_address: editing ? orNull(form.email_from_address) : typed(form.email_from_address),
        email_subject_template: editing
          ? orNull(form.email_subject_template)
          : typed(form.email_subject_template),
      }
    case 'jira':
      return {
        jira_base_url: form.jira_base_url,
        jira_auth_email: form.jira_auth_email,
        jira_api_token: typed(form.jira_api_token),
        jira_project_key: form.jira_project_key,
        // Emptied means "the default the placeholder shows", never "absent":
        // an absent key is skipped by update, so clearing a stored "Bug" and
        // pressing Save used to close the dialog and keep "Bug".
        jira_issue_type: form.jira_issue_type || 'Task',
      }
    case 'linear':
      return {
        linear_api_key: typed(form.linear_api_key),
        linear_team_id: form.linear_team_id,
        linear_state_id: editing ? orNull(form.linear_state_id) : typed(form.linear_state_id),
        linear_label_ids: editing ? orNull(form.linear_label_ids) : typed(form.linear_label_ids),
      }
    case 'pagerduty':
      return {
        pagerduty_routing_key: typed(form.pagerduty_routing_key),
        // Always sent: the select has no empty option, and the API reads a
        // null as "back to the default" anyway.
        pagerduty_severity: form.pagerduty_severity || DEFAULT_PAGERDUTY_SEVERITY,
      }
    case 'teams':
      return { teams_webhook_url: typed(form.teams_webhook_url) }
    case 'demo_sink':
      // A local sink carries no channel configuration at all, and the API
      // refuses any it is sent: name, switch and schedule only.
      return {}
  }
}

/** The write-only secrets an edit can be asked to carry again. */
export type ReenteredSecret = 'jira_api_token' | 'webhook_header_value'

/**
 * The stored secrets this edit must send again, each with why, keyed by field.
 *
 * A blank secret on edit means "keep the stored one", but the API keeps it only
 * for the endpoint it was saved for: a save that moves the Jira site, or the
 * webhook target, without the secret is refused (a stored secret must never
 * follow an endpoint someone else typed). The dialog asks first instead.
 *
 * The Jira site is shown, so only a change of ORIGIN asks (case, a trailing dot
 * or slash and the default port are the same site). The webhook target URL is
 * write-only and itself a secret, so the form cannot tell whether a newly typed
 * URL keeps the host: any typed URL asks for the header value again, unless the
 * header is being removed with it.
 */
export function destinationSecretsToReenter(
  form: DestinationFormState,
  existing: AlertDestination | null,
  { removeWebhookHeader = false }: { removeWebhookHeader?: boolean } = {},
): Partial<Record<ReenteredSecret, string>> {
  if (!existing) return {}
  if (
    form.type === 'jira'
    && existing.jira_api_token_set
    && !form.jira_api_token.trim()
    && urlOriginChanged(existing.jira_base_url, form.jira_base_url)
  ) {
    return {
      jira_api_token: 'Enter the API token again: the stored one is only sent to the Jira site it was saved for.',
    }
  }
  if (
    form.type === 'webhook'
    && !removeWebhookHeader
    && existing.webhook_header_name
    && form.webhook_header_name.trim()
    && form.target_url.trim()
    && !form.webhook_header_value.trim()
  ) {
    return {
      webhook_header_value:
        'Enter the header value again: the stored one is only sent to the host it was saved for.',
    }
  }
  return {}
}

/**
 * Client-side checks the inputs' own `required` cannot express, keyed by the
 * payload field they belong beside.
 *
 * The webhook header is a PAIR — the API refuses a name without a value on
 * create — and nothing on the form said so: a name typed alone failed as a raw
 * 422, and on edit a new name with no value and nothing stored was sent and
 * silently produced a header with no secret. A stored secret whose endpoint
 * moved must be typed again ({@link destinationSecretsToReenter}).
 */
export function destinationFormProblems(
  form: DestinationFormState,
  existing: AlertDestination | null,
  options: { removeWebhookHeader?: boolean } = {},
): Partial<Record<keyof DestinationFormState, string>> {
  return { ...webhookHeaderProblems(form, existing, options), ...destinationSecretsToReenter(form, existing, options) }
}

function webhookHeaderProblems(
  form: DestinationFormState,
  existing: AlertDestination | null,
  { removeWebhookHeader = false }: { removeWebhookHeader?: boolean },
): Partial<Record<keyof DestinationFormState, string>> {
  if (form.type !== 'webhook' || removeWebhookHeader) return {}
  const name = form.webhook_header_name.trim()
  const value = form.webhook_header_value.trim()
  const storedName = existing?.webhook_header_name ?? null
  if (value && !name) {
    return { webhook_header_name: 'Name the header this secret is sent in.' }
  }
  // A value is needed alongside a name unless one is already stored for it.
  if (name && !value && !storedName) {
    return { webhook_header_value: 'Enter the value sent in this header, or clear its name.' }
  }
  if (!name && storedName) {
    return {
      webhook_header_name: 'Use "Remove secret header" to stop sending it, or keep its name.',
    }
  }
  return {}
}

/** Human names for the payload keys a server error can point at. */
export const DESTINATION_FIELD_LABELS: Readonly<Record<string, string>> = {
  type: 'Channel',
  name: 'Name',
  enabled: 'Destination enabled',
  delivery_schedule_cron: 'Delivery schedule',
  weekly_digest_enabled: 'Weekly digest',
  plan_changes_enabled: 'Plan changes',
  webhook_url: 'Webhook URL',
  bot_token: 'Bot token',
  chat_id: 'Chat ID',
  target_url: 'Target URL',
  webhook_header_name: 'Secret header name',
  webhook_header_value: 'Secret header value',
  email_recipients: 'Recipients',
  email_from_address: 'From address',
  email_subject_template: 'Subject template',
  jira_base_url: 'Base URL',
  jira_auth_email: 'Auth email',
  jira_api_token: 'API token',
  jira_project_key: 'Project key',
  jira_issue_type: 'Issue type',
  linear_api_key: 'API key',
  linear_team_id: 'Team ID',
  linear_state_id: 'State ID',
  linear_label_ids: 'Label IDs',
  pagerduty_routing_key: 'Integration key',
  pagerduty_severity: 'Severity',
  teams_webhook_url: 'Webhook URL',
}
