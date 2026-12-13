import { api } from './client'
import type { ReleaseList, ReleaseScorecard } from '../types'

export const releasesApi = {
  /** `GET /releases`: the versions that branches ship in, newest first. */
  list: (slug: string, signal?: AbortSignal) =>
    api.get<ReleaseList>(`/projects/${slug}/releases`, signal),

  /** `GET /releases/scorecard`: the version goes in the query string, where `+` is safe once encoded. */
  scorecard: (slug: string, version: string, branchId?: string, signal?: AbortSignal) => {
    const sp = new URLSearchParams({ version })
    if (branchId) sp.set('branch_id', branchId)
    return api.get<ReleaseScorecard>(`/projects/${slug}/releases/scorecard?${sp.toString()}`, signal)
  },
}
