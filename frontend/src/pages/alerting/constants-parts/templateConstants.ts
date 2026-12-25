import { MAX_INBOX_NOTE_LENGTH } from "@/api/alerting"
import type { AlertDestinationType, AlertMessageFormat } from "@/types"

export const MESSAGE_FORMAT_OPTIONS: Record<AlertDestinationType, { value: AlertMessageFormat; label: string }[]> = {
  slack: [
    { value: 'plain', label: 'Plain text' },
    { value: 'slack_mrkdwn', label: 'Slack mrkdwn' },
  ],
  telegram: [
    { value: 'plain', label: 'Plain text' },
    { value: 'telegram_html', label: 'Telegram HTML' },
    { value: 'telegram_markdownv2', label: 'Telegram MarkdownV2' },
  ],
  webhook: [
    { value: 'plain', label: 'Plain text' },
  ],
  email: [
    { value: 'plain', label: 'Plain text' },
  ],
  jira: [
    { value: 'plain', label: 'Plain text' },
  ],
  linear: [
    { value: 'plain', label: 'Plain text' },
  ],
  // The routing key's event summary and the Teams card body are both plain
  // text: neither speaks Slack's or Telegram's markup.
  pagerduty: [
    { value: 'plain', label: 'Plain text' },
  ],
  teams: [
    { value: 'plain', label: 'Plain text' },
  ],
  // Local demo sink renders plain text only (recorded locally, never sent).
  demo_sink: [
    { value: 'plain', label: 'Plain text' },
  ],
}

export const FORMAT_HELP: Record<AlertMessageFormat, string[]> = {
  plain: [
    'No rich formatting. Placeholders are inserted as plain text.',
  ],
  slack_mrkdwn: [
    '*bold*',
    '_italic_',
    '~strike~',
    '`code`',
    'Slack mrkdwn does not support underline.',
  ],
  telegram_html: [
    '<b>bold</b>',
    '<i>italic</i>',
    '<u>underline</u>',
    '<s>strike</s>',
    '<code>code</code>',
  ],
  telegram_markdownv2: [
    '*bold*',
    '_italic_',
    '__underline__',
    '~strike~',
    '`code`',
  ],
}

/**
 * The message format a rule keeps when it is pointed at another destination.
 *
 * Formats are per channel, so `slack_mrkdwn` chosen for a Slack destination is
 * refused by the API once the rule routes to Telegram — and the format
 * Select rendered blank, because the value was not among its options. A format
 * the new channel supports is kept; anything else falls back to plain text,
 * which every channel accepts.
 */
export function messageFormatForDestination(
  current: AlertMessageFormat,
  destinationType: AlertDestinationType,
): AlertMessageFormat {
  return MESSAGE_FORMAT_OPTIONS[destinationType].some(option => option.value === current)
    ? current
    : 'plain'
}

// The backend's own token pattern (`_ALERT_TEMPLATE_VAR_RE` in
// alert_templates.py), so the two agree about what counts as a variable.
const TEMPLATE_VARIABLE_PATTERN = /\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g

/**
 * Variables in a template that the given list does not know, in first-seen
 * order. A typo such as `${scope_nme}`, or an item variable used in
 * the message template, used to surface only as a 422 after submit, printed
 * far below the textarea it was about.
 */
export function unknownTemplateVariables(
  template: string,
  options: readonly { name: string }[],
): string[] {
  const known = new Set(options.map(option => option.name))
  const unknown: string[] = []
  for (const match of template.matchAll(TEMPLATE_VARIABLE_PATTERN)) {
    const name = match[1]
    if (name !== undefined && !known.has(name) && !unknown.includes(name)) unknown.push(name)
  }
  return unknown
}

/**
 * How much room is left in a note, said only once it is worth saying.
 *
 * Both note editors hand {@link MAX_INBOX_NOTE_LENGTH} to `maxLength`, and a
 * `maxLength` that has been reached does not warn, error or truncate visibly —
 * it silently stops accepting keystrokes. Somebody pasting a stack trace into an
 * incident note therefore watches their typing stop with nothing on screen
 * saying why, and the obvious reading is that the page has frozen.
 *
 * Returns `null` for the overwhelmingly common case, because a counter that is
 * always on screen is noise on every note anyone actually writes: incident notes
 * are a sentence, and 2000 characters is roughly a page and a half. It appears
 * only inside the last {@link NOTE_BUDGET_WARNING_AT} characters — far enough
 * ahead that a reader can still choose to be brief, close enough not to be
 * decoration.
 *
 * The exhausted case gets its own sentence rather than "0 characters left",
 * which states the number without stating the consequence — and the consequence
 * (keystrokes are being dropped right now) is the entire reason this exists.
 */
export const NOTE_BUDGET_WARNING_AT = 200

export function noteBudgetLabel(length: number): string | null {
  const remaining = MAX_INBOX_NOTE_LENGTH - length
  if (remaining > NOTE_BUDGET_WARNING_AT) return null
  // `<= 0` and not `=== 0`: `maxLength` makes a negative unreachable by typing,
  // but a draft restored from state is not typing, and "-12 characters left"
  // would be the one number here nobody can act on.
  if (remaining <= 0) return 'Full — further characters are not being accepted'
  return `${remaining} characters left`
}

export function findTemplateVariableToken(value: string, cursor: number) {
  const beforeCursor = value.slice(0, cursor)
  const start = beforeCursor.lastIndexOf('${')
  if (start === -1) return null
  if (beforeCursor.indexOf('}', start) !== -1) return null
  const query = beforeCursor.slice(start + 2)
  if (!/^[a-zA-Z0-9_]*$/.test(query)) return null
  return { start, end: cursor, query }
}
