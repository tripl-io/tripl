import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { SignalVerdictSummary } from '@/types'
import { VerdictSummary } from './VerdictSummary'

vi.mock('@/api/eventMetrics', () => ({
  eventMetricsApi: { getSignalVerdictSummary: vi.fn() },
}))

import { eventMetricsApi } from '@/api/eventMetrics'

const NO_COUNTS = { expected: 0, tracking_bug: 0, false_positive: 0, real_issue: 0 }

const SUMMARY: SignalVerdictSummary = {
  since: '2026-09-01T00:00:00Z',
  until: '2026-10-01T00:00:00Z',
  days: 30,
  total: 12,
  counts: { expected: 1, tracking_bug: 0, false_positive: 3, real_issue: 8 },
  precision: 8 / 11,
  scopes_total: 3,
  scopes: [
    {
      scan_config_id: 'scan-1',
      scope_type: 'event',
      scope_ref: 'evt-1',
      scope_name: 'Signup',
      total: 5,
      counts: { ...NO_COUNTS, false_positive: 3, real_issue: 2 },
      precision: 0.4,
    },
    {
      scan_config_id: null,
      scope_type: 'metric',
      scope_ref: 'met-1',
      scope_name: null,
      total: 1,
      counts: { ...NO_COUNTS, expected: 1 },
      precision: null,
    },
  ],
}

function renderSummary() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <VerdictSummary slug="demo" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('VerdictSummary', () => {
  it('shows the line and opens the per-scope table', async () => {
    vi.mocked(eventMetricsApi.getSignalVerdictSummary).mockResolvedValue(SUMMARY)
    renderSummary()

    expect(
      await screen.findByText(
        'Last 30 days: 12 verdicts · 8 real issues · 3 false positives · precision 73%',
      ),
    ).toBeInTheDocument()
    expect(eventMetricsApi.getSignalVerdictSummary).toHaveBeenCalledWith('demo', 30)

    fireEvent.click(screen.getByRole('button', { name: 'By scope' }))
    const link = await screen.findByRole('link', { name: 'Event · Signup' })
    expect(link).toHaveAttribute('href', expect.stringContaining('/monitoring/event/evt-1'))
    expect(screen.getByText('40%')).toBeInTheDocument()
    expect(screen.getByText('deleted metric')).toBeInTheDocument()
    expect(screen.getByText('n/a')).toBeInTheDocument()
    expect(screen.getByText('Showing the 2 worst of 3 scopes.')).toBeInTheDocument()
  })

  it('renders nothing when nobody has given a verdict', async () => {
    vi.mocked(eventMetricsApi.getSignalVerdictSummary).mockResolvedValue({
      ...SUMMARY,
      total: 0,
      counts: NO_COUNTS,
      precision: null,
      scopes: [],
      scopes_total: 0,
    })
    const { container } = renderSummary()
    await waitFor(() => expect(eventMetricsApi.getSignalVerdictSummary).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when the summary cannot be read', async () => {
    vi.mocked(eventMetricsApi.getSignalVerdictSummary).mockRejectedValue(new Error('boom'))
    const { container } = renderSummary()
    await waitFor(() => expect(eventMetricsApi.getSignalVerdictSummary).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})
