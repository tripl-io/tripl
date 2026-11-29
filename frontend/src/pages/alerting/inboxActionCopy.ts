/**
 * The Inbox's plain-language copy for the reader who arrived from a message:
 * kept apart from the card so a test, and the docs, can quote it.
 */

/**
 * The line above an incident a link named (`?incident=`). A message's link
 * is the usual way in, but the bell and an event's alerts link build the same
 * URL, so it says what messages call the thing rather than where the reader
 * came from. Then what to do, and what happens if nobody acts. No "signal on
 * the event's chart": a metric or lifecycle incident has no event chart.
 */
export const FROM_MESSAGE_LINE =
  'Messages call this an alert; here it is an incident. Check what changed, then say below what it was. Left alone, it stays open and the rule can alert again.'

/**
 * What each action does, in a few words, shown under its button rather than
 * only in a tooltip that a phone and a reader who never hovers both miss.
 */
export const INBOX_ACTION_CAPTIONS = {
  acknowledge: "I'm on it",
  resolve: 'Filed as handled',
  mute: "Don't notify for a set time",
  unmute: 'Notify again now',
  reopen: 'Back to open',
  false_positive: 'Wrong alert: detection gets stricter for good',
} as const
