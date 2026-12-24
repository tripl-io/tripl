import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BranchProvider } from '@/components/branch-context'
import { HealthWorstList } from '@/components/health/health-worst-list'
import { PanelLink } from '@/pages/OverviewPanelLink'
import { FieldBreakdownLink } from '@/pages/events/eventFormFields'
import { useActiveBranchId, useBranchLinkProps } from './useBranch'

vi.mock('@/api/planBranches', () => ({
  planBranchesApi: {
    list: vi.fn(async () => ({
      total: 1,
      items: [{ id: 'br-1', project_id: 'p', name: 'checkout', kind: 'working', status: 'draft' }],
    })),
  },
}))

describe('useBranchLinkProps', () => {
  it.each([
    ['/p/demo/events', 'br-1', '/p/demo/events?branch=br-1'],
    ['/p/demo/events?q=x', 'br-1', '/p/demo/events?q=x&branch=br-1'],
    ['/p/demo/events?q=x', null, '/p/demo/events?q=x'],
  ])('builds a shareable address for %s on %s', (path, branchId, to) => {
    let built = ''
    function Reader() {
      built = useBranchLinkProps()(path, branchId).to
      return null
    }
    render(<Reader />)
    expect(built).toBe(to)
  })
})

// A link to main is only a link to main while every wrapper forwards the
// navigation state along with the address.
describe('components that render a branch link', () => {
  beforeEach(() => localStorage.clear())

  function Panel() {
    const branchLink = useBranchLinkProps()
    return <PanelLink {...branchLink('/p/demo/events', null)}>Open main</PanelLink>
  }
  function Breakdown() {
    const branchLink = useBranchLinkProps()
    return (
      <FieldBreakdownLink
        column="screen"
        href={branchLink('/p/demo/events', null)}
        state="collected"
        onShowBreakdowns={() => {}}
      />
    )
  }
  const worst = [
    { event_id: 'e1', name: 'paywall_shown', score: 18, grade: 'unhealthy' as const, top_issue: null },
  ]
  function Probe() {
    return (
      <>
        <output aria-label="branch">{useActiveBranchId() ?? 'main'}</output>
        <output aria-label="address">{useLocation().pathname}</output>
      </>
    )
  }

  it.each([
    ['PanelLink', <Panel key="panel" />, '/p/demo/events'],
    ['FieldBreakdownLink', <Breakdown key="breakdown" />, '/p/demo/events'],
    ['HealthWorstList', <HealthWorstList key="worst" slug="demo" items={worst} />, '/p/demo/monitoring/event/e1'],
  ])('%s opens main from a branch', async (_, link, lands) => {
    localStorage.setItem('tripl-branch:demo', 'br-1')
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={['/p/demo/start']}>
          <BranchProvider slug="demo">
            <Probe />
            {link}
          </BranchProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    )
    expect(screen.getByRole('status', { name: 'branch' })).toHaveTextContent('br-1')
    fireEvent.click(screen.getByRole('link'))
    await waitFor(() => expect(screen.getByRole('status', { name: 'branch' })).toHaveTextContent('main'))
    expect(screen.getByRole('status', { name: 'address' })).toHaveTextContent(lands)
  })
})
