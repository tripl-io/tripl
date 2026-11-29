/**
 * The Inbox's plain-language copy for the reader who arrived from a message:
 * kept apart from the card so a test, and the docs, can quote it.
 */

/**
 * The line above an incident opened from an alert's link. Three words name one
 * case: the message said "alert", this page says "incident", and the event's
 * chart and the Anomalies page say "signal". It also says what happens if
 * nobody acts, which is the question the message leaves open.
 */
export const FROM_MESSAGE_LINE =
  "You came from an alert message. Here the alert is an incident; on the event's chart the same change is a signal. Left alone, it stays open and the rule can alert again."

/**
 * What each action does, in a few words, shown under its button rather than
 * only in a tooltip that a phone and a reader who never hovers both miss.
 */
export const INBOX_ACTION_CAPTIONS = {
  acknowledge: "I'm on it",
  resolve: 'Fixed or explained',
  mute: "Don't notify for a set time",
  unmute: 'Notify again now',
  reopen: 'Back to open',
  false_positive: 'Wrong alert: detection gets stricter for good',
} as const
