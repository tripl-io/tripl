import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { stopAllMetricCollectionWatches } from '@/hooks/useMetricCollectionWatcher'
import MonitoringDetailPage from './MonitoringDetailPage'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  dropToZeroSignal,
  eventFixture,
  eventTypeFixture,
  installEventDetailFetch,
  metricPoint,
  mockJsonResponse,
  renderEventDetail,
} from '@/test/monitoringDetail.test-helpers'

const { toastSuccess } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
}))
vi.mock('sonner', () => ({
  toast: { success: toastSuccess, error: vi.fn() },
  Toaster: () => null,
}))

vi.mock('@/components/ui/chart-lazy', () => ({
  MetricsChart: ({
    data,
    forecast,
    valueFormatter,
    tooltipFormatter,
    sigmaThreshold,
  }: {
    data?: Array<{ bucket: string; count?: number }>
    forecast?: unknown[]
    valueFormatter?: (value: number) => string
    tooltipFormatter?: (value: number) => string
    sigmaThreshold?: number
  }) => (
    <div
      data-testid="metrics-chart"
      data-forecast-count={forecast?.length ?? 0}
      // The band multiplier the page handed the chart; the chart's
      // own honouring of it is pinned in chart.test.tsx.
      data-sigma-threshold={sigmaThreshold ?? ''}
      data-points={data?.length ?? 0}
      data-first-bucket={data?.[0]?.bucket ?? ''}
      data-first-count={data?.[0]?.count ?? ''}
      // Probe the optional formatter: percent metrics turn 0.08 into '8%'.
      data-value-sample={valueFormatter ? valueFormatter(0.08) : ''}
      // Probe the tooltip spelling on a sub-1 and a four-digit value.
      data-tooltip-sample={tooltipFormatter ? tooltipFormatter(0.0045) : ''}
      data-tooltip-large={tooltipFormatter ? tooltipFormatter(1234) : ''}
      data-axis-small={valueFormatter ? valueFormatter(0.0045) : ''}
    />
  ),
  MetricsMultiSeriesChart: ({
    series,
    emptyLabel,
    seriesLabel,
    valueFormatter,
  }: {
    series: Array<{ label: string }>
    emptyLabel?: string
    seriesLabel?: string
    valueFormatter?: (value: number) => string
  }) => (
    <div
      data-testid="multi-chart"
      data-labels={series.map(item => item.label).join('|')}
      data-series-label={seriesLabel ?? ''}
      // Probe the optional formatter: percent metrics turn 0.08 into '8%'.
      data-value-sample={valueFormatter ? valueFormatter(0.08) : ''}
    >
      {series.length ? series.map(item => <span key={item.label}>{item.label}</span>) : emptyLabel}
    </div>
  ),
}))

afterEach(() => {
  // Collect watches are detached from the page, so one test's run must not
  // keep polling into the next. Unmount first: stopping a watch notifies every
  // mounted reader.
  cleanup()
  stopAllMetricCollectionWatches()
  vi.restoreAllMocks()
})

describe('MonitoringDetailPage event detail', () => {
  it('renders the event-aware detail with signal summary and routes Edit to the edit page', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([eventTypeFixture()])
      }
      if (url.endsWith('/api/v1/projects/demo/meta-fields')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo/properties')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/history')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/metrics')) {
        return mockJsonResponse({
          scope: 'event',
          scan_config_id: 'scan-1',
          event_id: 'event-1',
          event_type_id: 'type-1',
          interval: '1h',
          latest_signal: {
            scan_config_id: 'scan-1',
            scope_type: 'event',
            scope_ref: 'event-1',
            state: 'recent',
            event_id: 'event-1',
            event_type_id: null,
            bucket: '2026-01-02T00:00:00Z',
            actual_count: 200,
            expected_count: 100,
            stddev: 10,
            z_score: 4.2,
            direction: 'spike',
          },
          data: [metricPoint('2026-01-02T00:00:00Z', 200)],
          forecast: [],
        })
      }
      if (url.includes('/api/v1/projects/demo/events/event-1/photos')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/comments')) return mockJsonResponse([])
      if (url.includes('/api/v1/users?')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/settings/photo-limits')) return mockJsonResponse({ photo_max_size_mb: 10 })
      if (url.endsWith('/api/v1/projects/demo/events/event-1')) return mockJsonResponse(eventFixture())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) {
        return mockJsonResponse({ id: 'scan-1', app_version_column: null })
      }
      if (url.includes('/api/v1/projects/demo/annotations')) return mockJsonResponse([])

      if (url.includes('/api/v1/projects/demo/events/event-1/properties')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/health')) return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404, headers: { 'Content-Type': 'application/json' } })
      const ambient = matchAmbientGet(input, ['auth-status', 'dependencies', 'distribution-drifts', 'docs-backlinks', 'event-type-owners', 'implementation-tickets', 'members', 'planned-events', 'variable-drifts', 'property-drifts', 'properties', 'seasonality', 'top-movers', 'subscriptions'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderEventDetail()

    expect(await screen.findByRole('heading', { name: 'checkout_completed' })).toBeInTheDocument()
    // The signal card derived from latest_signal; the old banner repeated it.
    // The move itself is stated once, in the hero headline (numbers and change), not again here.
    expect(screen.getByTestId('signal-verdict-card')).not.toHaveTextContent(/Spike/)
    expect(screen.getByTestId('signal-headline')).toHaveTextContent(/200 vs 100.+\+100%/)
    expect(screen.queryByText(/Volume spike detected/)).not.toBeInTheDocument()
    // Fields table shows the schema field with its sensitivity chip. The field
    // also heads a row of the Spec card, so the name can appear twice.
    expect(screen.getAllByText('country').length).toBeGreaterThanOrEqual(1)
    // One spec card, below the chart tabs: the definition follows the signal
    // and the chart whatever the event's status.
    const specCards = screen.getAllByTestId('event-spec-card')
    expect(specCards).toHaveLength(1)
    const tabs = screen.getAllByRole('tab')[0]!
    expect(
      tabs.compareDocumentPosition(specCards[0]!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(screen.getByText('PII')).toBeInTheDocument()
    // Real breakdown column from the event surfaces in the side column.
    expect(screen.getByText('platform')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
    expect(await screen.findByText('edit-page')).toBeInTheDocument()
  })
})

function renderLegacyEventDetail() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/p/demo/events/detail/event-1']}>
        <Routes>
          {/* Legacy scope-less shape mounted directly to exercise the defensive
              scope default; in the app this URL redirects to the canonical route. */}
          <Route path="/p/:slug/events/detail/:eventId" element={<MonitoringDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('MonitoringDetailPage event-detail header and semantics', () => {
  it('renders without crashing when mounted from the legacy scope-less route', async () => {
    installEventDetailFetch()
    renderLegacyEventDetail()

    // resolveDetailScope defaults to the event scope when only an eventId is
    // present, so the page renders the event hero instead of throwing.
    expect(await screen.findByRole('heading', { name: 'checkout_completed' })).toBeInTheDocument()
  })

  it('titles the page when the event has no name', async () => {
    // acme-ios holds one event whose name is the empty string. The <h1>
    // rendered it raw, so the page had an empty top-level heading.
    installEventDetailFetch({ event: { ...eventFixture(), name: '' } })
    renderEventDetail()

    expect(
      await screen.findByRole('heading', { level: 1, name: '(unnamed event)' }),
    ).toBeInTheDocument()
  })

  it('keeps only live actions in the primary row and tucks coming-soon ones into an overflow menu', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    // Live actions stay in the primary row, enabled.
    // The section nav is the one way to the charts and the spec.
    expect(screen.queryByRole('button', { name: 'Charts' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Spec' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Edit' })).toBeEnabled()
    // Watch became a live action in #259; the test previously passed only
    // because the unmocked subscription GET threw silently.
    expect(await screen.findByRole('button', { name: 'Watch' })).toBeEnabled()

    // Coming-soon actions no longer sit in the primary row as inert disabled buttons.
    expect(screen.queryByRole('button', { name: 'Implementation' })).not.toBeInTheDocument()

    // They live behind an overflow ("…") menu instead.
    expect(screen.getByRole('button', { name: 'More actions' })).toBeInTheDocument()
  })

  it('surfaces an inline volume-vs-baseline mini-chart beside the signal summary', async () => {
    installEventDetailFetch({
      latestSignal: dropToZeroSignal(),
      metricsData: [
        metricPoint('2026-01-01T00:00:00Z', 120),
        {
          ...metricPoint('2026-01-02T00:00:00Z', 0),
          is_anomaly: true,
          anomaly_direction: 'drop',
          expected_count: 120,
          stddev: 6,
          z_score: -20,
        },
      ],
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    // The claim in the banner ("vs. baseline") is now visible in context: a
    // compact chart sits in the hero, not only behind the Metrics tab, and it
    // reuses the already-fetched series (both points reach it).
    const miniChart = within(await screen.findByTestId('signal-volume-chart'))
      .getByTestId('metrics-chart')
    expect(miniChart).toHaveAttribute('data-points', '2')
  })

  it('hands the signal mini-chart the served sigma threshold', async () => {
    installEventDetailFetch({ latestSignal: dropToZeroSignal(), sigmaThreshold: 6 })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const miniChart = within(await screen.findByTestId('signal-volume-chart'))
      .getByTestId('metrics-chart')
    expect(miniChart).toHaveAttribute('data-sigma-threshold', '6')
  })

  it('names the baseline instead of titling a chart that cannot draw one', async () => {
    // expected_count/stddev are persisted only on FLAGGED buckets, so the
    // dashed expectation has a single non-null point and paints nothing. The
    // panel was titled "Volume vs. baseline" above one bare series — the
    // comparison that justifies the alert, promised and then not shown.
    installEventDetailFetch({
      latestSignal: {
        scan_config_id: 'scan-1',
        scope_type: 'event',
        scope_ref: 'event-1',
        state: 'recent',
        event_id: 'event-1',
        event_type_id: null,
        bucket: '2026-01-02T00:00:00Z',
        actual_count: 8_400,
        expected_count: 2_915,
        stddev: 140,
        z_score: 39.6,
        direction: 'spike',
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const panel = within(await screen.findByTestId('signal-volume-chart'))
    expect(panel.getByText('Volume')).toBeInTheDocument()
    expect(panel.queryByText(/vs\. baseline/i)).toBeNull()
    // Locale-safe: the page groups through toLocaleString, like every other count.
    expect(
      panel.getByText('baseline 2,915 at the flagged bucket'),
    ).toBeInTheDocument()
  })

  it('keeps a sub-unit baseline readable instead of rounding it to the no-baseline case', async () => {
    // `expected_count` is a mean of prior buckets, so a rare event's baseline is
    // legitimately below 1. The caption's `> 0` gate admits it and then
    // `Math.round` printed "baseline 0" — the caption contradicting the gate
    // that had just decided a baseline existed, on the same page whose signal
    // card already formats this value-aware.
    installEventDetailFetch({
      latestSignal: { ...dropToZeroSignal(), expected_count: 0.4, z_score: -6.2 },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const panel = within(await screen.findByTestId('signal-volume-chart'))
    expect(
      panel.getByText('baseline 0.4 at the flagged bucket'),
    ).toBeInTheDocument()
    expect(panel.queryByText(/baseline 0 at the flagged bucket/)).toBeNull()
  })

  it('shows the event discussion on the detail page, where viewers now land', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(
      await screen.findByText('Nothing raised yet. Questions and notes here stay out of the spec.'),
    ).toBeInTheDocument()
  })

  it('counts the discussion in the hero and jumps to it', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    // The thread sits below the tabs; the chip says it exists and how big it is.
    const chip = await screen.findByRole('button', { name: 'Discussion (0)' })
    // Spied, not replaced and deleted: deleting it also removed test-setup's
    // polyfill, and every Radix Select opened later in the file then threw.
    const scrollIntoView = vi.spyOn(Element.prototype, 'scrollIntoView')
    try {
      fireEvent.click(chip)
      expect(scrollIntoView).toHaveBeenCalled()
      expect(document.getElementById('event-discussion')).not.toBeNull()
    } finally {
      scrollIntoView.mockRestore()
    }
  })

  it('states a signal once: one Signal card, one Discuss entry, no banner', async () => {
    installEventDetailFetch({ latestSignal: { ...dropToZeroSignal(), actual_count: 81, z_score: -6.5 } })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })
    await screen.findByTestId('signal-verdict-card')

    expect(screen.queryByText(/Volume drop detected/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Discuss' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'View alerts' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Discussion/ })).toBeInTheDocument()
    // Annotate lives with the flagged bucket's sentence, next to the chart.
    expect(await screen.findByRole('button', { name: 'Annotate' })).toBeInTheDocument()
  })

  it('marks one event as verified from the overflow menu', async () => {
    const spy = installEventDetailFetch()
    const base = spy.getMockImplementation()!
    spy.mockImplementation(async (input, init) => {
      if (String(input).includes('/api/v1/projects/demo/events/bulk-update')) return mockJsonResponse({})
      return base(input, init)
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    fireEvent.keyDown(screen.getByRole('button', { name: 'More actions' }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /Mark as verified/ }))

    await waitFor(() => {
      const post = spy.mock.calls.find(([url]) => String(url).includes('/events/bulk-update'))
      expect(post).toBeDefined()
      const body = JSON.parse(String(post![1]?.body)) as Record<string, unknown>
      expect(body).toMatchObject({ event_ids: ['event-1'], reviewed: true })
    })
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('Marked as verified'))
  })

  it('omits the signal mini-chart when the event has no active anomaly', async () => {
    installEventDetailFetch() // latest_signal defaults to null → no signal, no chart
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.queryByTestId('signal-volume-chart')).not.toBeInTheDocument()
  })

  it('states the flagged bucket as one sentence and says why it was flagged', async () => {
    installEventDetailFetch({ latestSignal: dropToZeroSignal(), sigmaThreshold: 4 })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const summary = await screen.findByTestId('signal-summary')
    expect(summary.textContent).toContain('dropped to zero')
    expect(summary.textContent).not.toMatch(/z\s*=/)
  })

  it('names a zero baseline in the summary rather than dropping the clause', async () => {
    installEventDetailFetch({
      latestSignal: {
        ...dropToZeroSignal(),
        direction: 'spike',
        actual_count: 137,
        expected_count: 0,
        stddev: 1,
        z_score: 9.1,
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const summary = await screen.findByTestId('signal-summary')
    expect(summary.textContent).toContain('no baseline to compare against')
    expect(summary.textContent).not.toMatch(/[+-]?\d+% (above|below)/)
  })

  it('states a partial drop as a % below the expectation', async () => {
    installEventDetailFetch({
      latestSignal: {
        ...dropToZeroSignal(),
        actual_count: 81,
        expected_count: 100,
        stddev: 6,
        z_score: -3.3,
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const summary = await screen.findByTestId('signal-summary')
    expect(summary.textContent).toMatch(/19% below/)
    expect(summary.textContent).not.toContain('dropped to zero')
  })

  it('shows platform share anomalies separately from breakdown volume series', async () => {
    installEventDetailFetch({
      breakdowns: {
        event_id: 'event-1',
        scan_config_id: 'scan-1',
        interval: '1h',
        columns: ['platform'],
        selected_column: 'platform',
        series: [
          {
            breakdown_value: 'ios',
            is_other: false,
            total_count: 60,
            data: [metricPoint('2026-01-02T00:00:00Z', 10)],
            parity_anomalies: [
              {
                bucket: '2026-01-02T00:00:00Z',
                actual_share: 0.1,
                expected_share: 0.5,
                stddev: 0.02,
                z_score: -20,
                direction: 'drop',
              },
            ],
          },
        ],
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const breakdownsTab = screen.getByRole('tab', { name: /Breakdowns/i })
    fireEvent.pointerDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.click(breakdownsTab)

    expect(await screen.findByText('platform share anomalies')).toBeInTheDocument()
    expect(screen.getByLabelText('ios share drop: 50.0% -> 10.0%')).toBeInTheDocument()

    // Event-scope breakdowns keep today's rendering exactly: the 'events'
    // label and NO value formatter (regression guard).
    const chart = screen.getByTestId('multi-chart')
    expect(chart).toHaveAttribute('data-series-label', 'events')
    expect(chart).toHaveAttribute('data-value-sample', '')
  })

  it('filters breakdown series to the selected values', async () => {
    const point = metricPoint('2026-01-02T00:00:00Z', 10)
    installEventDetailFetch({
      breakdowns: {
        event_id: 'event-1',
        scan_config_id: 'scan-1',
        interval: '1h',
        columns: ['platform'],
        selected_column: 'platform',
        series: [
          { breakdown_value: 'ios', is_other: false, total_count: 60, data: [point], parity_anomalies: [] },
          { breakdown_value: 'android', is_other: false, total_count: 40, data: [point], parity_anomalies: [] },
          { breakdown_value: 'web', is_other: false, total_count: 20, data: [point], parity_anomalies: [] },
        ],
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const breakdownsTab = screen.getByRole('tab', { name: /Breakdowns/i })
    fireEvent.pointerDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.click(breakdownsTab)

    // Default: every value renders.
    const chart = await screen.findByTestId('multi-chart')
    expect(chart).toHaveAttribute('data-labels', 'ios|android|web')

    // Picking one value isolates its series…
    fireEvent.click(screen.getByRole('button', { name: 'Toggle android' }))
    await waitFor(() =>
      expect(screen.getByTestId('multi-chart')).toHaveAttribute('data-labels', 'android'))
    expect(screen.getByRole('button', { name: 'Toggle android' }))
      .toHaveAttribute('aria-pressed', 'true')

    // …picking a second adds it (response order preserved)…
    fireEvent.click(screen.getByRole('button', { name: 'Toggle web' }))
    await waitFor(() =>
      expect(screen.getByTestId('multi-chart')).toHaveAttribute('data-labels', 'android|web'))

    // …and "Show all" resets to the full set.
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
    await waitFor(() =>
      expect(screen.getByTestId('multi-chart')).toHaveAttribute('data-labels', 'ios|android|web'))
  })
})
