import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { branchReviewsApi } from '@/api/planBranches'
import type { BranchReviewQueue, BranchReviewQueueItem } from '@/types'
import { OverviewWaitingOnYou } from './OverviewWaitingOnYou'

vi.mock('@/api/planBranches', () => ({ branchReviewsApi: { listMine: vi.fn() } }))

function item(overrides: Partial<BranchReviewQueueItem>): BranchReviewQueueItem {
  return {
    project_id: 'p-1',
    project_slug: 'shop',
    project_name: 'Shop',
    branch_id: 'b-1',
    branch_name: 'checkout',
    status: 'ready_for_review',
    author: { id: 'u-1', name: 'Ada', email: 'ada@example.com' },
    requested_at: new Date(Date.now() - 3600_000).toISOString(),
    waiting_seconds: 3600,
    can_approve: true,
    ...overrides,
  }
}

function renderPanel(queue: BranchReviewQueue) {
  vi.mocked(branchReviewsApi.listMine).mockResolvedValue(queue)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <OverviewWaitingOnYou currentSlug="shop" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.clearAllMocks()
})

describe('OverviewWaitingOnYou', () => {
  it('lists the rows in the order the API gave, linking to each branch', async () => {
    renderPanel({
      total: 2,
      items: [
        item({
          branch_id: 'b-old',
          branch_name: 'older',
          project_slug: 'docs',
          project_name: 'Docs',
          waiting_seconds: 5 * 86400,
        }),
        item({ branch_id: 'b-new', branch_name: 'newer', status: 'approved' }),
      ],
    })
    const list = await screen.findByRole('list', { name: 'Waiting on you' })
    const [first, second] = within(list).getAllByRole('listitem') as [HTMLElement, HTMLElement]
    const rows = [first, second]
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining('older'),
      expect.stringContaining('newer'),
    ])
    expect(within(first).getByRole('link')).toHaveAttribute(
      'href',
      expect.stringMatching(/\/p\/docs\/branches\/b-old$/),
    )
    // The project is named only when it is not the one being looked at.
    expect(first).toHaveTextContent('Docs')
    expect(second).not.toHaveTextContent('Shop')
    expect(first).toHaveTextContent('by Ada')
    expect(within(second).getByText('Approved')).toBeInTheDocument()
  })

  it('marks a review that has waited three days or more', async () => {
    renderPanel({
      total: 2,
      items: [
        item({ branch_id: 'b-1', waiting_seconds: 4 * 86400 }),
        item({ branch_id: 'b-2', branch_name: 'fresh', waiting_seconds: 2 * 86400 }),
      ],
    })
    expect(await screen.findByText('Waiting 4 days')).toBeInTheDocument()
    expect(screen.queryByText(/Waiting 2 days/)).toBeNull()
  })

  it('marks a row the reader may not approve as view only', async () => {
    renderPanel({
      total: 2,
      items: [
        item({ branch_id: 'b-v', branch_name: 'viewed', can_approve: false }),
        item({ branch_id: 'b-e', branch_name: 'edited' }),
      ],
    })
    const [viewed, edited] = (await screen.findAllByRole('listitem')) as [HTMLElement, HTMLElement]
    expect(viewed).toHaveTextContent('View only')
    expect(edited).not.toHaveTextContent('View only')
  })

  it('says how many more there are past the eight rows shown', async () => {
    const items = Array.from({ length: 10 }, (_, index) =>
      item({ branch_id: `b-${index}`, branch_name: `branch-${index}` }),
    )
    renderPanel({ total: 12, items })
    await screen.findByRole('list', { name: 'Waiting on you' })
    expect(screen.getAllByRole('listitem')).toHaveLength(8)
    expect(screen.getByText('4 more reviews not shown.')).toBeInTheDocument()
  })

  it('renders nothing when nothing is waiting', async () => {
    const { container } = renderPanel({ total: 0, items: [] })
    await vi.waitFor(() => expect(branchReviewsApi.listMine).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})
