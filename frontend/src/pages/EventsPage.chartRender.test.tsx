import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import EventsPage from './EventsPage'

const chart = vi.hoisted(() => ({ renders: 0 }))

vi.mock('./events/TabMetricsCard', () => ({
  TabMetricsCard: () => {
    chart.renders += 1
    return null
  },
}))

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

const EVENT = {
  id: 'event-1',
  project_id: 'project-1',
  event_type_id: 'type-1',
  event_type: { id: 'type-1', name: 'page', display_name: 'Page', color: '#0ea5e9' },
  name: 'checkout_view',
  description: '',
  order: 0,
  status: 'live',
  sunset_at: null,
  tags: [],
  field_values: [],
  meta_values: [],
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('EventsPage volume chart', () => {
  it('is not redrawn when the page re-renders for something it does not show', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.includes('/api/v1/projects/demo/events/tags')) return json([])
      if (url.includes('/api/v1/projects/demo/events/window-metrics')) return json([])
      if (url.includes('/api/v1/projects/demo/events?')) return json({ items: [EVENT], total: 1 })
      if (url.includes('/properties')) return json({ items: [], total: 0 })
      if (url.includes('health')) return json([])
      return json([])
    })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <TooltipProvider>
          <MemoryRouter initialEntries={['/p/demo/events']}>
            <Routes>
              <Route path="/p/:slug/events" element={<EventsPage />} />
            </Routes>
          </MemoryRouter>
        </TooltipProvider>
      </QueryClientProvider>,
    )
    const checkbox = await screen.findByLabelText('Select checkout_view')
    await act(() => new Promise((resolve) => setTimeout(resolve, 100)))
    const before = chart.renders
    expect(before).toBeGreaterThan(0)

    fireEvent.click(checkbox)

    expect(await screen.findByRole('button', { name: 'Clear selection' })).toBeInTheDocument()
    expect(chart.renders).toBe(before)
  })
})
