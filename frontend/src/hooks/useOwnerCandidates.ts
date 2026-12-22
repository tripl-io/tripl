import { useMemo } from 'react'
import { useQuery, type QueryMeta } from '@tanstack/react-query'

import { usersApi } from '@/api/users'
import { useOrgDefaultProjectRoleQuery } from '@/hooks/useOrgDefaultProjectRole'
import { projectCandidates } from '@/lib/projectCandidates'
import { projectMembersQueryOptions, usersKey } from '@/lib/queryKeys'

/**
 * Who may be picked as the owner of an event or a metric in a project: the
 * people `GET /projects/{slug}/members` lists with access, plus those the
 * server also counts as members without a row ({@link projectCandidates}).
 * The server refuses anyone else.
 */
export function useOwnerCandidates(
  slug: string | undefined,
  { enabled = true, meta }: { enabled?: boolean; meta?: QueryMeta } = {},
) {
  const membersQuery = useQuery({
    ...projectMembersQueryOptions(slug),
    enabled: enabled && !!slug,
    meta,
  })
  const usersQuery = useQuery({ queryKey: usersKey(), queryFn: () => usersApi.list(), enabled, meta })
  const defaultRole = useOrgDefaultProjectRoleQuery({ enabled })

  const members = membersQuery.data
  const users = usersQuery.data
  const candidates = useMemo(
    () => projectCandidates(members, users, defaultRole.role),
    [members, users, defaultRole.role],
  )
  // Only a complete answer can say that somebody is NOT a member.
  const isReady = membersQuery.isSuccess && usersQuery.isSuccess && defaultRole.isSettled

  return useMemo(() => {
    const ids = new Set(candidates.map(c => c.user_id))
    return {
      /** True once the lists show this person cannot be picked. */
      hasLeft: (userId: string) => isReady && !ids.has(userId),
      /**
       * The picker's options. `keptId` is an owner already stored: it stays
       * listed, by name, when that person is no longer a member, because the
       * server accepts an unchanged owner.
       */
      options: (keptId?: string | null) => {
        const list = [
          { value: '', label: 'No owner' },
          ...candidates.map(c => ({ value: c.user_id, label: c.name || c.email })),
        ]
        if (keptId && !ids.has(keptId)) {
          const kept = users?.find(u => u.id === keptId)
          list.push({ value: keptId, label: kept ? kept.name || kept.email : 'Current owner' })
        }
        return list
      },
    }
  }, [candidates, users, isReady])
}
