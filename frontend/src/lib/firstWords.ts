/**
 * A single domain term: its plain-language definition and, where the concept has
 * a real home in the app, the route segment (relative to `/p/:slug`) it lives at.
 * `surface` names that page when it is not the term itself (an undocumented
 * event appears on Reconciliation); the link always reads "Open <page>" (#238).
 * `workspace` marks a path that is not under the project (`/settings/...`).
 * `formerly` lists the names a term had before the one-word-per-thing pass:
 * their anchors still land on the row, so a link written then keeps working.
 */
export type Term = {
  term: string
  definition: string
  path?: string
  surface?: string
  workspace?: boolean
  /** Also print "Formerly ..." on the row: only for a rename people still look for by its old name. */
  showFormerly?: boolean
  formerly?: readonly string[]
}

/**
 * The six words someone meets in their first ten minutes, often straight off a
 * Slack or Telegram message: everything else on this page can wait. A
 * Property here is a typed `${placeholder}`, not an event's data (that is a
 * Field), so the Field row does not borrow other tools' "event property".
 * Event and Tracking plan carry no "Open Events" link: the Events glossary
 * row below has it, and three links to one page said the same thing thrice.
 */
export const FIRST_WORDS: readonly Term[] = [
  {
    term: 'Source',
    definition:
      'The warehouse your app’s events already land in, connected once. tripl reads it on a schedule and never writes to it.',
    path: '/settings/data-sources',
    surface: 'Data sources',
    workspace: true,
  },
  {
    term: 'Event',
    definition:
      'One thing that happens in your product, under the exact name your app sends — a completed purchase or a screen view. Everything else in tripl is about events.',
  },
  {
    term: 'Field',
    definition:
      'A piece of data an event carries, such as a price or a screen name.',
    path: '/event-types',
    surface: 'Event types',
  },
  {
    term: 'Tracking plan',
    definition:
      'The written list of the events you expect and the fields each one carries. tripl checks it against what really arrives: undocumented events arrive without being in it, missing events are in it but stopped arriving.',
  },
  {
    term: 'Incident',
    definition:
      'A problem tripl found, such as a spike, a drop or a schema drift, that an alert rule sent to your team. It waits in the Inbox until somebody acts on it.',
    path: '/alerting',
    surface: 'Alerts',
  },
  {
    term: 'Alert',
    definition:
      'The message about an incident that reaches Slack, Telegram, email or another destination. An alert rule decides which problems send one, and where.',
    path: '/alerting?section=destinations',
    surface: 'Alerts',
  },
]
