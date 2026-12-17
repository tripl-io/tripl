import { defaultDestinationForm, defaultRuleForm, ruleFormToPayload } from './constants'
import { destinationFormToPayload, type CreateDestinationBody } from './destinationForm'

/** The channels the one-step card offers: the ones that need one or two fields. */
export type QuickChannel = 'slack' | 'telegram' | 'email'

export interface QuickAlertsDraft {
  channel: QuickChannel
  webhookUrl: string
  botToken: string
  chatId: string
  emailRecipients: string
}

export const EMPTY_QUICK_DRAFT: QuickAlertsDraft = {
  channel: 'slack',
  webhookUrl: '',
  botToken: '',
  chatId: '',
  emailRecipients: '',
}

/** Every morning at 09:00 in the project's time zone: one digest a day. */
export const QUICK_DIGEST_CRON = '0 9 * * *'

export const QUICK_RULE_NAME = 'Volume and release changes'

const DESTINATION_NAME: Record<QuickChannel, string> = {
  slack: 'Slack digest',
  telegram: 'Telegram digest',
  email: 'Email digest',
}

/** Whether every field the chosen channel needs has a value. */
export function quickDraftComplete(draft: QuickAlertsDraft): boolean {
  switch (draft.channel) {
    case 'slack':
      return draft.webhookUrl.trim() !== ''
    case 'telegram':
      return draft.botToken.trim() !== '' && draft.chatId.trim() !== ''
    case 'email':
      return draft.emailRecipients.trim() !== ''
  }
}

/**
 * The destination the card creates: the chosen channel, delivered as a daily
 * digest. Built through the destination dialog's own form, so every other
 * field is what that dialog would send.
 */
export function quickDestinationPayload(draft: QuickAlertsDraft): CreateDestinationBody {
  return destinationFormToPayload(
    {
      ...defaultDestinationForm(draft.channel),
      name: DESTINATION_NAME[draft.channel],
      delivery_schedule_cron: QUICK_DIGEST_CRON,
      webhook_url: draft.channel === 'slack' ? draft.webhookUrl.trim() : '',
      bot_token: draft.channel === 'telegram' ? draft.botToken.trim() : '',
      chat_id: draft.channel === 'telegram' ? draft.chatId.trim() : '',
      email_recipients: draft.channel === 'email' ? draft.emailRecipients.trim() : '',
    },
    null,
  )
}

/**
 * The alert rule the card creates: volume changes (project total, event types,
 * events) and release regressions, nothing else. It starts from the rule
 * editor's defaults and sets every finding kind by name, so a later change to
 * a default cannot widen this rule.
 */
export function quickRulePayload(): ReturnType<typeof ruleFormToPayload> {
  return ruleFormToPayload({
    ...defaultRuleForm(),
    name: QUICK_RULE_NAME,
    include_project_total: true,
    include_event_types: true,
    include_events: true,
    include_release_regressions: true,
    include_schema_drifts: false,
    include_distribution_drifts: false,
    include_variable_value_drifts: false,
    include_metrics: false,
    include_source_freshness: false,
    include_lifecycle: false,
    include_property_drifts: false,
  })
}

/** The copyable hand-off for a member who cannot create destinations. */
export function quickAlertsOwnerInstructions(pageUrl: string): string {
  return [
    'Hi! Could you set up tripl alerts for our project? It takes one step:',
    '',
    `1. Open ${pageUrl}`,
    '2. Under "Where should alerts go?", pick Slack, Telegram or Email and fill in the channel.',
    '3. Press "Create daily digest".',
    '',
    'That creates a destination and an alert rule that sends a daily digest of volume changes and release regressions.',
    'Creating destinations needs the editor or owner role, which I do not have.',
  ].join('\n')
}
