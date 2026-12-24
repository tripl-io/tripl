import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/api/client'
import { RefreshFailedNotice, type RefreshableQuery } from '.'

function query(overrides: Partial<RefreshableQuery> = {}): RefreshableQuery {
  return { isRefetchError: false, isFetching: false, error: null, refetch: vi.fn(async () => undefined), ...overrides }
}
const failed = (overrides: Partial<RefreshableQuery> = {}) =>
  query({ isRefetchError: true, error: new ApiError('boom', 500), ...overrides })
const gone = () => failed({ error: new ApiError('Metric not found', 404) })

describe('RefreshFailedNotice', () => {
  it.each([
    ['no query failed', [query(), query({ isFetching: true })]],
    ['a first load failed, with nothing older to show', [query({ error: new ApiError('boom', 500) })]],
    ['there are no queries', []],
  ])('says nothing when %s', (_, queries) => {
    const { container } = render(<RefreshFailedNotice queries={queries} what="this metric" />)
    expect(container).toBeEmptyDOMElement()
  })

  it('names what is stale and retries only the queries that failed', () => {
    const queries = [query(), failed(), failed()]
    render(<RefreshFailedNotice queries={queries} what="this metric" className="mb-4" />)
    expect(screen.getByRole('status')).toHaveTextContent('Could not refresh this metric. Showing older data.')
    expect(screen.getByRole('status')).toHaveClass('mb-4')

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(queries.map((q) => vi.mocked(q.refetch).mock.calls.length)).toEqual([0, 1, 1])
  })

  it('disables Retry while a failed query refetches, not while a healthy one does', () => {
    const { rerender } = render(<RefreshFailedNotice queries={[failed({ isFetching: true })]} what="this metric" />)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeDisabled()
    rerender(<RefreshFailedNotice queries={[failed(), query({ isFetching: true })]} what="this metric" />)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled()
  })

  it('says the item is gone on a 404, but not when another query failed some other way', () => {
    const { rerender } = render(<RefreshFailedNotice queries={[query(), gone()]} what="this metric" />)
    expect(screen.getByRole('status')).toHaveTextContent('this metric no longer exists')
    rerender(<RefreshFailedNotice queries={[gone(), failed()]} what="this metric" />)
    expect(screen.getByRole('status')).not.toHaveTextContent('no longer exists')
  })

  it('takes real query results: silent on a failed first load, shown over older data', async () => {
    const queryFn = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new Error('down'))
    function Page() {
      const result = useQuery({ queryKey: ['metric'], queryFn })
      return (
        <>
          <RefreshFailedNotice queries={[result]} what="this metric" />
          <p>{result.data ?? result.status}</p>
          <button type="button" onClick={() => void result.refetch()}>
            Load
          </button>
        </>
      )
    }
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Page />
      </QueryClientProvider>,
    )
    await screen.findByText('error')
    expect(screen.queryByText(/Showing older data/)).toBeNull()

    queryFn.mockResolvedValueOnce('v1')
    fireEvent.click(screen.getByRole('button', { name: 'Load' }))
    await screen.findByText('v1')

    queryFn.mockRejectedValueOnce(new Error('down'))
    fireEvent.click(screen.getByRole('button', { name: 'Load' }))
    await screen.findByText(/Showing older data/)
    expect(screen.getByText('v1')).toBeInTheDocument()

    queryFn.mockResolvedValueOnce('v2')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await screen.findByText('v2')
    await waitFor(() => expect(screen.queryByText(/Showing older data/)).toBeNull())
  })
})
