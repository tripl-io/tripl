import { useQuery } from '@tanstack/react-query'

import { orgsApi } from '@/api/orgs'
import { useActiveOrg } from '@/components/active-org-context'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { orgMembersKey } from '@/api/orgGroups'
import type { UserListItem } from '@/types'

/** How many names the welcome names before it stops; more reads as a roster. */
const MAX_NAMES = 3

/**
 * The people who can add a member to a project, by name: the active
 * organization's owners and admins (display name, else address), owners first.
 * Empty until known, and on a failed read, where the caller falls back to
 * naming the role. Shares the members cache entry the rest of the app uses.
 */
export function useOrgAdminNames({ enabled = true }: { enabled?: boolean } = {}): string[] {
  const { slug } = useActiveOrg()
  const { data } = useQuery({
    queryKey: orgMembersKey(slug ?? ''),
    queryFn: () => orgsApi.members(slug as string),
    enabled: enabled && !!slug,
    meta: SILENT_ERROR_META,
    staleTime: 60_000,
  })
  return adminNames(data ?? [])
}

export function adminNames(members: readonly Pick<UserListItem, 'name' | 'email' | 'role'>[]): string[] {
  const rank = (role: string) => (role === 'owner' ? 0 : 1)
  return members
    .filter((member) => member.role === 'owner' || member.role === 'admin')
    .sort((a, b) => rank(a.role) - rank(b.role))
    .slice(0, MAX_NAMES)
    .map((member) => member.name?.trim() || member.email)
}
