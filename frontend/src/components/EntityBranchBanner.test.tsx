import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BranchProvider } from '@/components/branch-context'
import { useActiveBranchId } from '@/hooks/useBranch'
import { planBranchesKey } from '@/lib/queryKeys'
import { EntityBranchBanner } from './EntityBranchBanner'

vi.mock('@/api/planBranches', () => ({
  planBranchesApi: {
    list: vi.fn(async () => ({
      total: 2,
      items: [
        { id: 'main-id', project_id: 'p', name: 'main', kind: 'main', status: 'merged' },
        { id: 'proj-4770', project_id: 'p', name: 'PROJ-4770', kind: 'working', status: 'ready_for_review' },
      ],
    })),
  },
}))

function Probe() {
  const { pathname, search } = useLocation()
  return (
    <>
      <output aria-label="branch">{useActiveBranchId() ?? 'main'}</output>
      <output aria-label="address">{pathname + search}</output>
    </>
  )
}

function renderBanner(activeBranchId: string | null, rowBranchId: string, mainPath?: string) {
  if (activeBranchId) localStorage.setItem('tripl-branch:demo', activeBranchId)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/p/demo/start']}>
        <BranchProvider slug="demo">
          <Probe />
          <EntityBranchBanner
            slug="demo"
            rowBranchId={rowBranchId}
            path="/p/demo/monitoring/event/e1"
            mainPath={mainPath}
          />
        </BranchProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { queryClient }
}

const branchShown = () => screen.getByRole('status', { name: 'branch' }).textContent
const addressShown = () => screen.getByRole('status', { name: 'address' }).textContent

/** Cmd/Ctrl+click: the browser opens a tab, which jsdom cannot, so its default is cancelled. */
function clickIntoNewTab(link: HTMLElement) {
  const cancel = (event: Event) => event.preventDefault()
  window.addEventListener('click', cancel)
  try {
    fireEvent.click(link, { ctrlKey: true })
    fireEvent.click(link, { metaKey: true })
  } finally {
    window.removeEventListener('click', cancel)
  }
}

beforeEach(() => {
  localStorage.clear()
})

describe('EntityBranchBanner', () => {
  it('names the branch a row lives on and offers main when the reader is on that branch', async () => {
    renderBanner('proj-4770', 'proj-4770', '/p/demo/events')
    const banner = await screen.findByTestId('entity-branch-banner')
    expect(banner.textContent).toContain('PROJ-4770')
    // The status in the words every branch surface uses, not the raw enum.
    expect(banner.textContent).toContain('Ready for review')
    expect(screen.queryByRole('alert')).toBeNull()
    const link = screen.getByRole('link', { name: 'View main plan' })
    expect(link).toHaveAttribute('href', '/p/demo/events')
    fireEvent.click(link)
    expect(addressShown()).toBe('/p/demo/events')
    expect(branchShown()).toBe('main')
  })

  it.each([
    { link: 'View main plan', active: 'proj-4770', row: 'proj-4770' },
    { link: 'Switch to main', active: 'proj-4770', row: 'main-id' },
    { link: 'Switch to PROJ-4770', active: null, row: 'proj-4770' },
  ])('keeps this tab on its branch when "$link" is opened in a new tab', async ({ link, active, row }) => {
    renderBanner(active, row, '/p/demo/events')
    clickIntoNewTab(await screen.findByRole('link', { name: link }))
    expect(addressShown()).toBe('/p/demo/start')
    expect(branchShown()).toBe(active ?? 'main')
  })

  it("never points main at the branch row's own address", async () => {
    // Reads are lenient: main would render the same branch row under a
    // mismatch warning, and its Save would 404. Without somewhere on main to go,
    // the banner names the branch and offers no link.
    renderBanner('proj-4770', 'proj-4770')
    const banner = await screen.findByTestId('entity-branch-banner')
    expect(banner.textContent).toContain('PROJ-4770')
    expect(screen.queryByRole('link', { name: 'View main plan' })).toBeNull()
  })

  it('offers the switch when a pasted branch link is opened with main active', async () => {
    renderBanner(null, 'proj-4770')
    const link = await screen.findByRole('link', { name: 'Switch to PROJ-4770' })
    expect(link).toHaveAttribute('href', '/p/demo/monitoring/event/e1?branch=proj-4770')
    expect(screen.getByTestId('entity-branch-banner').textContent).toContain('you are viewing main')
    // A mismatch is announced: the page below it cannot save there.
    expect(screen.getByRole('alert')).toBe(screen.getByTestId('entity-branch-banner'))
    fireEvent.click(link)
    expect(addressShown()).toBe('/p/demo/monitoring/event/e1?branch=proj-4770')
    expect(branchShown()).toBe('proj-4770')
  })

  it('says nothing for a main row read with main active', async () => {
    const { queryClient } = renderBanner(null, 'main-id')
    // Wait for the branches query to settle, so "nothing" is the answer to the
    // loaded list rather than to the loading state.
    await waitFor(() =>
      expect(queryClient.getQueryState(planBranchesKey('demo'))?.status).toBe('success'),
    )
    expect(screen.queryByTestId('entity-branch-banner')).toBeNull()
  })

  it('points a main row back to main when another branch is active', async () => {
    renderBanner('proj-4770', 'main-id')
    const link = await screen.findByRole('link', { name: 'Switch to main' })
    expect(link).toHaveAttribute('href', '/p/demo/monitoring/event/e1')
    fireEvent.click(link)
    expect(addressShown()).toBe('/p/demo/monitoring/event/e1')
    expect(branchShown()).toBe('main')
  })
})
