import { isNotFoundError } from './not-found-error'
import { StaleDataNotice } from './stale-data-notice'

/** The part of a TanStack query result the notice reads; pass the result itself. */
export interface RefreshableQuery {
  isRefetchError: boolean
  isFetching: boolean
  error: unknown
  refetch: () => Promise<unknown>
}

/**
 * Says that data on screen could not be refreshed, for every query a page reads.
 * It renders nothing on a FIRST load that failed (`isLoadingError`): there is no
 * older data to show then, and the page takes an ErrorState instead.
 */
export function RefreshFailedNotice({
  queries,
  what,
  className,
}: {
  queries: readonly RefreshableQuery[]
  /** What could not be refreshed, as it reads mid-sentence: "this metric". */
  what: string
  className?: string
}) {
  const failed = queries.filter((query) => query.isRefetchError)
  if (failed.length === 0) return null
  // One missing part among other failures does not mean the item itself is gone.
  const gone = failed.every((query) => isNotFoundError(query.error))
  return (
    <StaleDataNotice
      className={className}
      message={
        gone
          ? `Refresh failed: ${what} no longer exists. Showing older data.`
          : `Could not refresh ${what}. Showing older data.`
      }
      retrying={failed.some((query) => query.isFetching)}
      onRetry={() => {
        failed.forEach((query) => void query.refetch())
      }}
    />
  )
}
