import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { reconciliationApi } from '@/api/reconciliation'
import { scansApi } from '@/api/scans'
import type { ScanConfig, ScanJob } from '@/types'

import { OverviewFirstScan } from './OverviewFirstScan'

vi.mock('@/api/reconciliation', () => ({
  reconciliationApi: {
    shadowEvents: vi.fn(async () => ({ items: [], total: 7, new_count: 7 })),
    deadEvents: vi.fn(async () => ({ items: [], total: 3, days: 30 })),
  },
}))

const scan = { id: 'scan-1', name: 'Web events', time_column: 'event_time', interval: '1h' } as unknown as ScanConfig
const firstRead = { id: 'job-1', status: 'completed', result_summary: {} } as unknown as ScanJob

vi.mock('@/api/scans', () => ({
  scansApi: {
    list: vi.fn(async () => [scan]),
    listJobs: vi.fn(async () => [firstRead]),
    replayMetrics: vi.fn(async () => ({})),
  },
}))

const auth = (role: 'owner' | 'member'): AuthContextValue => ({
  user: {
    id: 'u1',
    email: 'u@example.com',
    name: 'U',
    role,
    is_platform_admin: false,
    orgs: [],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
  status: 'authenticated',
  error: null,
  isLoggingOut: false,
  logout: async () => {},
  refresh: () => {},
})

function renderBlock(role: 'owner' | 'member' = 'owner') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={auth(role)}>
        <MemoryRouter>
          <OverviewFirstScan slug="demo" branchId={null} scanConfigId="scan-1" />
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  localStorage.clear()
})

describe('OverviewFirstScan', () => {
  it('shows both counts and a link to reconciliation', async () => {
    renderBlock()
    expect(await screen.findByText('7')).toBeInTheDocument()
    expect(screen.getByText('3')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open reconciliation' })).toHaveAttribute(
      'href',
      '/p/demo/reconciliation',
    )
  })

  it('leaves placeholder-named events out of the missing count and says so', async () => {
    const event = { event_id: 'd1', event_type_id: 't', event_type_name: 'Screen', last_seen_at: null, created_at: '2026-01-01T00:00:00Z' }
    vi.mocked(reconciliationApi.deadEvents).mockResolvedValueOnce({
      items: [{ ...event, name: 'gone' }, { ...event, event_id: 'd2', name: '${action}' }],
      total: 2,
      days: 30,
    })
    renderBlock()
    expect(await screen.findByText(/1 event with placeholder names hidden/)).toBeInTheDocument()
    expect(screen.getByText('1')).toBeInTheDocument()
  })

  it('opens the existing replay dialog, seeded with 30 days, from the fill-in prompt', async () => {
    renderBlock()
    fireEvent.click(await screen.findByRole('button', { name: /Replay the last 30 days/ }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('keeps the counts but drops the fill-in prompt for a daily scan', async () => {
    vi.mocked(scansApi.list).mockResolvedValueOnce([{ ...scan, interval: '1d' } as unknown as ScanConfig])
    renderBlock()
    expect(await screen.findByText('7')).toBeInTheDocument()
    await waitFor(() => expect(scansApi.listJobs).toHaveBeenCalled())
    expect(screen.queryByText('Fill in the last 30 days?')).not.toBeInTheDocument()
  })

  it('hands a non-owner the owner instructions instead of a replay button', async () => {
    renderBlock('member')
    await waitFor(() => expect(screen.getByText('Fill in the last 30 days?')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /Replay the last 30 days/ })).not.toBeInTheDocument()
  })
})
