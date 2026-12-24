import { useQueries } from '@tanstack/react-query'
import { Navigate, useLocation, useParams } from 'react-router-dom'

import { orgsApi } from '@/api/orgs'
import { ErrorState } from '@/components/error-state'
import { PageSkeleton } from '@/components/states/skeletons'
import { orgHomePath, resolveLegacyProjectOrg } from '@/lib/activeOrg'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { orgProjectsKey } from '@/lib/queryKeys'
import { shouldRetryQuery } from '@/lib/queryRetry'
import type { OrgMembership } from '@/types'

/**
 * The half of the legacy `/p/:slug` redirect that someone in several
 * organizations needs: ask each organization for its projects, then go to the
 * one that holds the slug ({@link resolveLegacyProjectOrg}). Loaded on demand —
 * see `LegacyProjectRoute`.
 */
export function MultiOrgLegacyRedirect({ orgs }: { orgs: readonly OrgMembership[] }) {
  const location = useLocation()
  const { slug } = useParams<{ slug: string }>()
  const holdings = useQueries({
    queries: orgs.map((org) => ({
      queryKey: orgProjectsKey(org.slug),
      queryFn: () => orgsApi.projects(org.slug),
      meta: SILENT_ERROR_META,
    })),
  })
  if (holdings.some((query) => query.isPending)) {
    return <PageSkeleton variant="list" label="Opening the project…" />
  }
  const holders = orgs.filter((_, index) => holdings[index]?.data?.some((project) => project.slug === slug))
  // An organization that did not answer may be the one holding the slug. With
  // no holder found, guessing would replace the link with the wrong address.
  // A refusal (a suspended organization's 403) is an answer: a retry would only
  // repeat it, and this page has no navigation to leave by.
  const failed = holdings.filter(
    (query) => query.isLoadingError && shouldRetryQuery(0, query.error),
  )
  if (holders.length === 0 && failed.length > 0) {
    return (
      <div className="p-6">
        <ErrorState
          title="The project could not be opened"
          description="One of your organizations did not answer, so this link cannot be matched to a project yet."
          error={failed[0]?.error}
          onRetry={() => {
            for (const query of failed) void query.refetch()
          }}
        />
      </div>
    )
  }
  const org = resolveLegacyProjectOrg(orgs, holders) ?? orgs[0]?.slug ?? null
  return (
    <Navigate
      to={`${orgHomePath(org)}${location.pathname}${location.search}${location.hash}`}
      replace
    />
  )
}
