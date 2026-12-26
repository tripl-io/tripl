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
 * `services/accounts/invitation_email.py`, kept equal by `test_first_contact_mirror`),
 * on the invite page, in the paste-ready invite text, in the README and in
 * the docs (`use/start-here.md`, `use/you-were-added.md`). Change them together.
 *
 * The facts and "nothing to set up" are for a member. An admin or an owner is
 * invited to run the organization, so they get only the first sentence.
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
      'Messages in your team’s channel when something breaks in your project’s events. A quiet day sends nothing.',
  },
  {
    title: 'What is expected of you',
    body:
      'Read what broke. If you know the cause, an editor marks it on the incident in tripl and a viewer tells an editor. An incident nobody handles stays open.',
  },
]

/** Whether an invitation at `role` is to use tripl rather than to run it. */
export function invitedToUse(role: string | null | undefined): boolean {
  return role !== 'admin' && role !== 'owner'
}

export interface InviteMessageInput {
  organizationName?: string | null
  link: string
  role?: string | null
}

/**
 * The message an inviter pastes into Slack, Telegram or email, in their own
 * voice. The link is often handed over by hand (an instance without SMTP sends
 * no email), and a bare link from a colleague says nothing about why to open it.
 */
export function inviteMessage({ organizationName, link, role }: InviteMessageInput): string {
  const where = organizationName ? `${organizationName} on tripl` : 'tripl'
  return [
    `I’ve invited you to join ${where}.`,
    invitedToUse(role)
      ? `${WHAT_TRIPL_IS} ${NOTHING_TO_SET_UP} You get those messages.`
      : WHAT_TRIPL_IS,
    `Accept the invitation here (the link works once): ${link}`,
  ].join('\n\n')
}
