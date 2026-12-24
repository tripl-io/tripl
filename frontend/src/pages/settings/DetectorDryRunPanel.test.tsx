import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { draftOf, fieldError, previewChangesOf } from './detectorDraft'
import { DetectorDryRunPanel } from './DetectorDryRunPanel'
import { recordUnhandledFetch } from '@/test/fetchGuard'

const SETTINGS = {
  id: 's1',
  project_id: 'p1',
  anomaly_detection_enabled: true,
  detect_project_total: true,
  detect_event_types: true,
  detect_events: true,
  detect_metrics: true,
  baseline_window_buckets: 168,
  min_history_buckets: 24,
  sigma_threshold: 3,
  min_expected_count: 100,
  recent_signal_window_hours: 24,
  anomaly_ingestion_settling_minutes: 120,
  holiday_country: null,
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
}

const KNOBS = {
  baseline_window_buckets: 168,
  detect_event_types: true,
  detect_events: true,
  detect_metrics: true,
  detect_project_total: true,
  min_expected_count: 100,
  min_history_buckets: 24,
  sigma_threshold: 3,
}

const TALLY = { expected: 0, false_positive: 0, none: 0, real_issue: 0, tracking_bug: 0 }
const ZERO = { appeared: 0, disappeared: 0, draft: 0, saved: 0 }

function job(overrides: Record<string, unknown> = {}) {
  return {
    cancel_requested: false,
    created_at: '2026-07-15T00:00:00Z',
    draft_settings: { ...KNOBS, sigma_threshold: 5 },
    id: 'job-1',
    ignore_overrides: false,
    project_id: 'p1',
    queue_position: 0,
    saved_settings: KNOBS,
    scopes_done: 0,
    scopes_total: 0,
    stale: false,
    status: 'pending',
    weeks: 2,
    window_end: '2026-07-15T00:00:00Z',
    window_start: '2026-07-01T00:00:00Z',
    ...overrides,
  }
}

function summary(overrides: Record<string, unknown> = {}) {
  return {
    appeared: 3,
    by_scope_type: { event: { appeared: 3, disappeared: 121, draft: 64, saved: 182 } },
    disappeared: 121,
    ignore_overrides: false,
    planned: ZERO,
    scopes_scored: 498,
    scopes_total: 498,
    scopes_unscored: 0,
    signals_draft: 64,
    signals_saved: 182,
    signals_truncated: 0,
    stored_signals_reference: 170,
    verdicts: {
      appeared: TALLY,
      disappeared: { ...TALLY, false_positive: 40, real_issue: 2, none: 79 },
    },
    weeks: 2,
    window_end: '2026-07-15T00:00:00Z',
    window_start: '2026-07-01T00:00:00Z',
    ...overrides,
  }
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

interface Calls {
  posts: { url: string; body: unknown }[]
}

function mockApi(handlers: {
  start?: () => Response
  get?: () => Response
  cancel?: () => Response
}): Calls {
  const calls: Calls = { posts: [] }
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST') {
      calls.posts.push({ url, body: init.body ? JSON.parse(String(init.body)) : undefined })
      if (url.endsWith('/cancel')) return handlers.cancel?.() ?? json(job({ status: 'cancelled' }))
      return handlers.start?.() ?? json(job(), 202)
    }
    if (url.includes('/signals')) return json({ items: [], total: 0, next_cursor: null })
    if (url.includes('/dry-runs/')) return handlers.get?.() ?? json(job())
    throw recordUnhandledFetch(url)
  })
  return calls
}

// The panel reads the Detection card's draft; this stands in for the card.
let showSigma: (value: string) => void = () => {}

function renderPanel(entry = '/settings', sigma = '3') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (value: string) => (
    <MemoryRouter initialEntries={[entry]}>
      <QueryClientProvider client={queryClient}>
        <DetectorDryRunPanel
          slug="demo"
          settings={SETTINGS as never}
          draft={{ ...draftOf(SETTINGS as never), sigma_threshold: value }}
        />
      </QueryClientProvider>
    </MemoryRouter>
  )
  const view = render(tree(sigma))
  showSigma = value => view.rerender(tree(value))
}

function setSigma(value: string) {
  act(() => showSigma(value))
}

afterEach(() => vi.restoreAllMocks())

describe('DetectorDryRunPanel', () => {
  it('enables Preview impact only for a changed draft or the overrides switch', () => {
    mockApi({})
    renderPanel()
    const button = screen.getByRole('button', { name: 'Preview impact' })
    expect(button).toBeDisabled()

    setSigma('5')
    expect(button).toBeEnabled()
    setSigma('3')
    expect(button).toBeDisabled()

    fireEvent.click(screen.getByRole('checkbox', { name: 'Ignore per-scope overrides' }))
    expect(button).toBeEnabled()
  })

  it('refuses an empty number rather than reading it as 0', () => {
    mockApi({})
    renderPanel()
    setSigma('')
    expect(screen.getByRole('button', { name: 'Preview impact' })).toBeDisabled()
    expect(screen.getByText(/Preview is off while a setting above is not a valid number/)).toBeInTheDocument()
  })

  it('refuses a decimal in a whole-number field', () => {
    const draft = { ...draftOf(SETTINGS as never), baseline_window_buckets: '12.5' }
    expect(previewChangesOf(draft, SETTINGS as never)).toBeNull()
    expect(fieldError('baseline_window_buckets', draft, SETTINGS as never)).toMatch(/whole number/)
  })

  it('sends only the changed knobs and shows the queue position', async () => {
    const calls = mockApi({
      start: () => json(job({ queue_position: 2 }), 202),
      get: () => json(job({ queue_position: 2 })),
    })
    renderPanel()
    setSigma('5')
    fireEvent.click(screen.getByRole('button', { name: 'Preview impact' }))

    expect(await screen.findByText('Waiting: 2 runs ahead')).toBeInTheDocument()
    expect(calls.posts[0]?.body).toEqual({
      draft: { sigma_threshold: 5 },
      weeks: 2,
      ignore_overrides: false,
    })
  })

  it('adopts the job a 409 names and polls it', async () => {
    mockApi({
      start: () => json({ detail: { message: 'A preview is already running.', job_id: 'job-9' } }, 409),
      get: () => json(job({ id: 'job-9', status: 'running', scopes_done: 140, scopes_total: 498 })),
    })
    renderPanel()
    setSigma('5')
    fireEvent.click(screen.getByRole('button', { name: 'Preview impact' }))

    expect(await screen.findByText('Scoring 140 of 498 series')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
  })

  it('resumes from ?dryRun= and stops polling at a final status', async () => {
    let gets = 0
    mockApi({
      get: () => {
        gets += 1
        return json(job({ status: 'completed', result_summary: summary() }))
      },
    })
    renderPanel('/settings?dryRun=job-1')

    expect(
      await screen.findByText('Last 2 weeks: 182 signals → 64 (121 disappear, 3 appear)'),
    ).toBeInTheDocument()
    await screen.findByText('No signals match.')
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 2300))
    })
    expect(gets).toBe(1)
  }, 10_000)

  it('always shows the caveat and the saving note with a result', async () => {
    mockApi({ get: () => json(job({ status: 'completed', result_summary: summary() })) })
    renderPanel('/settings?dryRun=job-1')

    await screen.findByText(/^Last 2 weeks:/)
    expect(
      await screen.findByText('As of now, for this period; not a count of alerts that were sent.'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Saving re-scores only the trailing 30 buckets; older signals stay as they are.'),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/Disappearing: 40 marked false positive, 2 marked real issue, 79 without a verdict\./),
    ).toBeInTheDocument()
    expect(screen.getByText(/Appearing: never stored, so rarely judged/)).toBeInTheDocument()
  })

  it('warns when the run was partial', async () => {
    mockApi({
      get: () =>
        json(
          job({
            status: 'partial',
            result_summary: summary({
              scopes_scored: 312,
              scopes_unscored: 186,
              partial_reason: 'time_budget',
            }),
          }),
        ),
    })
    renderPanel('/settings?dryRun=job-1')

    expect(
      await screen.findByText(
        'Scored 312 of 498 series (the busiest) within the time budget; counts cover only these.',
      ),
    ).toBeInTheDocument()
  })

  it('warns when the settings changed since the run', async () => {
    mockApi({
      get: () => json(job({ status: 'completed', stale: true, result_summary: summary() })),
    })
    renderPanel('/settings?dryRun=job-1')

    expect(
      await screen.findByText('Settings changed since this preview ran. Run it again.'),
    ).toBeInTheDocument()
  })

  it('cancels a running preview', async () => {
    const calls = mockApi({
      get: () => json(job({ status: 'running', scopes_done: 1, scopes_total: 10 })),
    })
    renderPanel('/settings?dryRun=job-1')

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(calls.posts.some(call => call.url.endsWith('/dry-runs/job-1/cancel'))).toBe(true))
  })

  it('counts planned signals in the tab labels and says a result is out of date once the fields move on', async () => {
    mockApi({
      get: () =>
        json(
          job({
            status: 'completed',
            result_summary: summary({
              planned: { ...ZERO, disappeared: 2, appeared: 1 },
            }),
          }),
        ),
    })
    renderPanel('/settings?dryRun=job-1', '5')

    expect(await screen.findByRole('tab', { name: 'Disappeared (123)' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Appeared (4)' })).toBeInTheDocument()

    // The run scored sigma 5; the fields now hold 6, which it never scored.
    expect(screen.queryByText(/Preview again to refresh it/)).toBeNull()
    setSigma('6')
    expect(screen.getByText(/Preview again to refresh it/)).toBeInTheDocument()
    setSigma('5')
    expect(screen.queryByText(/Preview again to refresh it/)).toBeNull()
  })

  it('shows a failed run', async () => {
    mockApi({ get: () => json(job({ status: 'failed', error_message: 'The worker stopped.' })) })
    renderPanel('/settings?dryRun=job-1')
    expect(await screen.findByText(/The preview failed: The worker stopped\./)).toBeInTheDocument()
  })
})

describe('DetectorDryRunPanel — the difference tabs', () => {
  it('moves between the two with the arrow keys and ties each to its list', async () => {
    mockApi({ get: () => json(job({ status: 'completed', result_summary: summary() })) })
    renderPanel('/settings?dryRun=job-1', '5')
    const first = await screen.findByRole('tab', { name: 'Disappeared (121)' })
    const second = screen.getByRole('tab', { name: 'Appeared (3)' })
    expect(screen.getByRole('tabpanel', { name: 'Disappeared (121)' })).toBeInTheDocument()

    act(() => first.focus())
    fireEvent.keyDown(first, { key: 'ArrowRight' })

    await waitFor(() => expect(second).toHaveAttribute('aria-selected', 'true'))
    expect(screen.getByRole('tabpanel', { name: 'Appeared (3)' })).toBeInTheDocument()
  })
})
