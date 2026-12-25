import type { AlertInboxAction, AlertInboxGroup, AlertInboxStatus } from '@/types'

/** The status filter, where `''` is "All" — the state with no `status=` param. */
export type InboxStatusFilter = AlertInboxStatus | ''

/**
 * One action request, as the card raises it.
 *
 * The action union is imported rather than redeclared: this file used to own a
 * five-member `InboxAction` copy that the API type then grew past when `note`
 * was added, and a card cannot ask for something the endpoint rejects.
 *
 * `mutedUntil` is resolved from an {@link INBOX_MUTE_CHOICES} entry at click
 * time, so the instant the confirmation names and the instant that is written
 * are the same one.
 *
 * Its three states are NOT interchangeable, and nothing downstream may branch
 * on truthiness:
 *
 *  - `undefined` — this action carries no mute value at all (every action that
 *    is not `mute`).
 *  - a string — mute until that instant.
 *  - `null` — mute with NO end date. The most far-reaching action on the page,
 *    and the one that looks most like "nothing was chosen" at a glance. Every
 *    guard on the path to the request body therefore tests `action === 'mute'`;
 *    a `&& mutedUntil` there silently drops the key from the body or skips the
 *    confirmation for exactly this case.
 */
export interface InboxActionVariables {
  group: AlertInboxGroup
  action: AlertInboxAction
  mutedUntil?: string | null
}
