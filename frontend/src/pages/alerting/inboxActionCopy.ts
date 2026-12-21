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
 * What each action does: the button's tooltip and its accessible description.
 * The sentences follow the dispatcher: acknowledge, resolve and false positive
 * hold back this incident until its scope fires anew; a mute holds for its
 * time whatever the signal does.
 */
export const INBOX_ACTION_CAPTIONS = {
  acknowledge:
    "I'm on it. Stops repeat alerts for this incident. If it stops and fires again, the rule can alert again.",
  resolve:
    'Filed as handled. Stops repeat alerts for this incident and closes its PagerDuty page, if any. If it stops and fires again, the rule can alert again.',
  mute: "Don't notify for a set time, or until you unmute. Holds even if this incident fires again.",
  unmute: 'Notify again now. Lifts the mute.',
  reopen: 'Back to open. Alerts resume.',
  false_positive:
    'Wrong alert: detection gets stricter for good, on the scopes of this incident only. Closes it. Asks first, and reports how many scopes changed.',
} as const

/**
 * The one visible line on the incident a link named, for those who can act.
 * Only that card: a hint under every button of every card was a wall of text.
 */
export const INBOX_CONSEQUENCES_LINE =
  'Acknowledge (someone is on it) and Resolve (handled) stop repeat alerts; if it stops and fires again, the rule can alert again. Mute holds for its time, even if it fires again.'
