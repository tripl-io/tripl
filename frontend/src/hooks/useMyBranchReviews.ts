import { useQuery } from '@tanstack/react-query'
import { branchReviewsApi } from '@/api/planBranches'
import { myBranchReviewsKey } from '@/lib/queryKeys'

/**
 * The branch reviews waiting on the signed-in user, across their projects.
 * One cached query shared by Home's panel and the Branches list's filter;
 * a failure just leaves the queue empty, it is an extra and never blocks a page.
 */
export function useMyBranchReviews(enabled = true) {
  return useQuery({
    queryKey: myBranchReviewsKey(),
    queryFn: () => branchReviewsApi.listMine(),
    enabled,
    staleTime: 60_000,
  })
}
