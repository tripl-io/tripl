import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { DryRunSignalList } from './DryRunSignalList'

function signal(index: number, overrides: Record<string, unknown> = {}) {
  return {
    actual_count: 10,
    bucket: `2026-07-0${index}T10:00:00Z`,
    change: 'disappeared',
    detector_kind: 'rolling',
    direction: 'spike',
    expected_count: 4,
    planned: false,
    scan_config_id: 'scan-1',
    scope_name: `signup_${index}`,
    scope_ref: `event-${index}`,
    scope_type: 'event',
    verdict: null,
    z_score: 4,
    ...overrides,
  }
}

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderList() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <DryRunSignalList slug="demo" jobId="job-1" change="disappeared" />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

afterEach(() => vi.restoreAllMocks())

describe('DryRunSignalList', () => {
  it('lists signals, links each to its chart and pages by cursor', async () => {
    const urls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
      const url = String(input)
      urls.push(url)
      if (url.includes('cursor=next-1')) {
        return json({ items: [signal(2)], total: 2, next_cursor: null })
      }
      return json({ items: [signal(1, { verdict: 'real_issue' })], total: 2, next_cursor: 'next-1' })
    })
    renderList()

    const link = await screen.findByRole('link', { name: /signup_1/ })
    expect(link.getAttribute('href')).toContain('/monitoring/event/event-1')
    expect(screen.getAllByText('Real issue').length).toBeGreaterThan(1)

    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(await screen.findByRole('link', { name: /signup_2/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument()
  })

  it('sends the verdict filter and restarts from the first page', async () => {
    const urls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
      urls.push(String(input))
      return json({ items: [], total: 0, next_cursor: null })
    })
    renderList()
    expect(await screen.findByText('No signals match.')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Verdict'), { target: { value: 'false_positive' } })
    await waitFor(() => expect(urls.some(url => url.includes('verdict=false_positive'))).toBe(true))
    expect(urls.at(-1)).not.toContain('cursor=')
  })

  it('shows a plain row when the scope has no chart page', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      json({ items: [signal(1, { scope_type: 'release_regression' })], total: 1, next_cursor: null }),
    )
    renderList()
    expect(await screen.findByText(/signup_1/)).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })
})
