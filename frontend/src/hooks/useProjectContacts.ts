import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { usersApi } from '@/api/users'
import { projectMembersQueryOptions, usersKey } from '@/lib/queryKeys'
import { personLabel, projectEditors, projectOwners } from '@/lib/projectContacts'

export interface ProjectContacts {
  /** Owners and admins of the organization: the owners of every project in it. */
  owners: string[]
  /** The project's explicit editors, owners left out. Empty without a slug. */
  editors: string[]
  /** True once the roster has answered, so an empty `owners` means "none listed". */
  isLoaded: boolean
}

/**
 * The names of who owns, and who edits, a project (lib/projectContacts.ts
 * says where each comes from). Without a slug only the owners are read, which
 * is the workspace screen's case: a member with no project yet.
 *
 * Shares the `['users']` and project-members queries with every other caller,
 * so asking here costs no request the page was not already making.
 */
export function useProjectContacts(
  slug: string | undefined,
  { enabled = true }: { enabled?: boolean } = {},
): ProjectContacts {
  const usersQuery = useQuery({
    queryKey: usersKey(),
    queryFn: () => usersApi.list(),
    enabled,
  })
  const membersQuery = useQuery({
    ...projectMembersQueryOptions(slug),
    enabled: enabled && !!slug,
  })
  return useMemo(() => {
    const owners = projectOwners(usersQuery.data ?? [])
    const ownerIds = new Set(owners.map((owner) => owner.id))
    return {
      owners: owners.map(personLabel),
      editors: projectEditors(membersQuery.data ?? [], ownerIds).map(personLabel),
      isLoaded: usersQuery.isSuccess,
    }
  }, [usersQuery.data, usersQuery.isSuccess, membersQuery.data])
}
