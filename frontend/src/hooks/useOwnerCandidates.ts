import { useMemo } from 'react'
import { useQuery, type QueryMeta } from '@tanstack/react-query'

import { usersApi } from '@/api/users'
import { useOrgDefaultProjectRole } from '@/hooks/useOrgDefaultProjectRole'
import { projectCandidates } from '@/lib/projectCandidates'
import { projectMembersQueryOptions, usersKey } from '@/lib/queryKeys'

/**
 * Who the pickers offer as the owner of an event or a metric in a project: the
 * people `GET /projects/{slug}/members` lists with access, plus those who have
 * it without a row ({@link projectCandidates}). The server also accepts people
 * whose only access is a group grant; no list the app reads names them, so do
 * not take absence from this list to mean an owner has left.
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
  const defaultRole = useOrgDefaultProjectRole({ enabled })

  // As in the comment thread: an answer that is not a list names nobody.
  const members = Array.isArray(membersQuery.data) ? membersQuery.data : undefined
  const users = usersQuery.data
  const candidates = useMemo(
    () => projectCandidates(members, users, defaultRole),
    [members, users, defaultRole],
  )
  return useMemo(() => {
    const ids = new Set(candidates.map(c => c.user_id))
    return {
      /** The same people, as the bulk bar takes them. */
      people: candidates.map(c => ({ id: c.user_id, name: c.name, email: c.email })),
      /**
       * The picker's options. `keptId` is an owner already stored or copied:
       * it stays listed, by name, when the candidates do not include them.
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
  }, [candidates, users])
}
