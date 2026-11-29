/**
 * What tripl is, said to the two people who meet it first.
 *
 * The person who sets tripl up needs one sentence they can repeat to their
 * team. The analyst who is told "from now on you use this" did not choose the
 * tool, so a pitch does not help them: they need three facts about themselves
 * (what it is for them, what will arrive, what is expected of them) and to
 * hear that there is nothing to set up.
 *
 * The same words appear in the invitation email (backend
 * `services/invitation_email.py`), on the invite page, in the paste-ready
 * invite text, in the README and in the docs (`use/start-here.md`,
 * `use/you-were-added.md`). Change them together.
 */

/** Two sentences for an invitee who has never heard of tripl. */
export const WHAT_TRIPL_IS =
  "tripl checks your team's tracking plan against the events that arrive in the warehouse and posts to your channel when something breaks."

export const NOTHING_TO_SET_UP = 'There is nothing for you to set up.'

export interface FirstContactFact {
  title: string
  body: string
}

/** The three facts for someone added to a project someone else configured. */
export const INVITED_FACTS: readonly FirstContactFact[] = [
  {
    title: 'What it is for you',
    body:
      'The reference for your project’s events: what an event means, whether it is arriving right now, and who owns it. In tripl, press ⌘K (Ctrl+K) to find one.',
  },
  {
    title: 'What will arrive',
    body:
      'Messages in your team’s channel when an event moves away from its usual level, each with a link to the event. A quiet day sends nothing.',
  },
  {
    title: 'What is expected of you',
    body:
      'Open the event from the link, look at the chart and say what it was. If nobody does, the alert closes on its own once the event is back to normal. A viewer only reads; an editor acts.',
  },
]

export interface InviteMessageInput {
  organizationName?: string | null
  link: string
}

/**
 * The message an inviter pastes into Slack, Telegram or email, in their own
 * voice. The link is often handed over by hand (an instance without SMTP sends
 * no email), and a bare link from a colleague says nothing about why to open it.
 */
export function inviteMessage({ organizationName, link }: InviteMessageInput): string {
  const where = organizationName ? `${organizationName} on tripl` : 'tripl'
  return [
    `I’ve invited you to join ${where}.`,
    `${WHAT_TRIPL_IS} ${NOTHING_TO_SET_UP} You get those messages, each with a link to the event.`,
    `Accept the invitation here (the link works once): ${link}`,
  ].join('\n\n')
}
