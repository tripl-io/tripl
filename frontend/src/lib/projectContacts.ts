/**
 * Who a newcomer can ask: the people who own a project and the people who
 * edit it, by name.
 *
 * Two sources, because neither holds both. The owners of a project are the
 * owners and admins of its organization (`isOwner` in lib/permissions.ts):
 * they have no row in `project_members`, so `GET /projects/{slug}/members`
 * never lists them. They come from the organization roster (`GET /users`,
 * which any member reads). The editors come from the project's own member
 * list; someone editing through the organization's default project access has
 * no row there either, so the editor list is the explicit ones only.
 *
 * Names only. The roster carries addresses too, and a welcome card is the
 * wrong place to print a colleague's email: a member without a display name
 * is shown by the part of the address before the `@`.
 */

import type { ProjectMember, UserListItem } from '@/types'

/** A person as a newcomer reads them: the display name, else the address's local part. */
export function personLabel(person: { name: string | null; email: string }): string {
  const name = person.name?.trim()
  // The project-member list fills `name` with the address when the account
  // has no display name; that is no name, so it gets the same treatment.
  if (name && name !== person.email.trim()) return name
  const local = person.email.split('@')[0]?.trim()
  return local || person.email
}

/** The owners first, then the admins; each group oldest account first, as the roster arrives. */
export function projectOwners(users: readonly UserListItem[]): UserListItem[] {
  return [
    ...users.filter((user) => user.role === 'owner'),
    ...users.filter((user) => user.role === 'admin'),
  ]
}

/** The project's explicit editors who are not already listed as owners. */
export function projectEditors(
  members: readonly ProjectMember[],
  ownerIds: ReadonlySet<string>,
): ProjectMember[] {
  return members.filter((member) => member.role === 'editor' && !ownerIds.has(member.user_id))
}

/**
 * "Ana", "Ana and Ben", "Ana, Ben and Chris", "Ana, Ben, Chris and 2 more";
 * `or` for a list the reader picks one from ("ask Ana or Ben").
 * Empty in, empty out: the caller decides what an empty list says.
 */
export function joinNames(names: readonly string[], shown = 3, conjunction: 'and' | 'or' = 'and'): string {
  if (names.length === 0) return ''
  if (names.length === 1) return names[0]!
  if (names.length <= shown) {
    return `${names.slice(0, -1).join(', ')} ${conjunction} ${names[names.length - 1]}`
  }
  return `${names.slice(0, shown).join(', ')} ${conjunction} ${names.length - shown} more`
}

/** Said in place of the names when the roster lists no owner or admin, or could not be read. */
export const FALLBACK_OWNER_LABEL = 'an organization owner'
