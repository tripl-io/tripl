import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import { stopAllMetricCollectionWatches } from '@/hooks/useMetricCollectionWatcher'
import MonitoringDetailPage from './MonitoringDetailPage'
import { personaAuth } from '@/test/persona'
import { SessionProject } from '@/test/PersonaProject'
import {
  installMetricDetailFetch,
  metricAnnotationFixture,
  metricSeriesPoint,
  renderMetricDetail,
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

vi.mock('@/components/sql-editor', () => ({
  SqlEditor: ({
    ariaLabel,
    value,
    readOnly,
  }: {
    ariaLabel?: string
    value: string
    readOnly?: boolean
  }) => <textarea aria-label={ariaLabel} value={value} readOnly={readOnly} onChange={() => {}} />,
}))

afterEach(() => {
  // Collect watches are detached from the page, so one test's run must not
  // keep polling into the next. Unmount first: stopping a watch notifies every
  // mounted reader.
  cleanup()
  stopAllMetricCollectionWatches()
  vi.restoreAllMocks()
})

describe('MonitoringDetailPage catalog-metric drilldown', () => {

  it('offers a viewer no edit, collect, delete or annotation controls', async () => {
    installMetricDetailFetch('1h')
    renderMetricDetail(personaAuth('viewer'))

    await screen.findByTestId('metrics-chart')
    expect(await screen.findByRole('heading', { name: 'Annotations' })).toBeInTheDocument()
    expect(screen.getByText(/Only editors and owners can add or remove them/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Collect now|Recompute/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Label')).not.toBeInTheDocument()
  })

  it('takes an Annotate handed over from the Anomalies list once the definition loads', async () => {
    // The row menu navigates here with the bucket in the location state. The
    // metric page paints a skeleton until its definition arrives, so focusing
    // on arrival found no form and the handoff looked ignored.
    installMetricDetailFetch('1h')
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={null}>
          <SessionProject session={null}>
            <MemoryRouter
              initialEntries={[
                {
                  pathname: '/p/demo/monitoring/metric/metric-1',
                  state: { annotateBucket: '2026-04-01T10:00:00Z' },
                },
              ]}
            >
              <Routes>
                <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
              </Routes>
            </MemoryRouter>
          </SessionProject>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const label = await screen.findByLabelText('Label')
    await waitFor(() => expect(label).toHaveFocus())
  })

  it('says a draft is not collected and invites a description', async () => {
    installMetricDetailFetch('1h', { status: 'draft' }, { data: [] })
    renderMetricDetail()

    expect(await screen.findByText("This metric is a draft and isn't collected.")).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Add a description…' })).toHaveAttribute(
      'href',
      '/p/demo/metrics/metric-1/edit',
    )
  })

  it('tells an active SQL metric with no values to compute now', async () => {
    installMetricDetailFetch('1h', {}, { data: [] })
    renderMetricDetail()

    expect(
      await screen.findByText('No values yet — compute now or wait for the next scheduled run.'),
    ).toBeInTheDocument()
  })

  it('opens on 7d like every scope and keeps the 1d interval as its granularity', async () => {
    const fetchSpy = installMetricDetailFetch('1d')
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-points', '1'))
    expect(chart).toHaveAttribute('data-first-bucket', '2026-01-02T00:00:00.000Z')
    const seriesUrl = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .find(url => url.includes('/api/v1/projects/demo/metrics/metric-1/series'))
    expect(seriesUrl).toBeDefined()
    const range = new URL(seriesUrl!, 'http://localhost').searchParams
    const from = new Date(range.get('from')!).getTime()
    const to = new Date(range.get('to')!).getTime()
    expect(to - from).toBe(7 * 24 * 60 * 60 * 1000)
  })

  it('threads the metric series sigma threshold into the chart', async () => {
    // A project that moved its sigma to 6: `adaptMetricSeries` has to carry the
    // served value, or the catalog metric's band falls back to 4 while the
    // event charts on the same page draw 6.
    installMetricDetailFetch('1h', {}, { sigma_threshold: 6 })
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-sigma-threshold', '6'))
  })

  it('keeps the hourly default for sub-daily metrics', async () => {
    installMetricDetailFetch('1h')
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-points', '2'))
  })

  it('renders percent-unit metrics ×100 in the stat card and chart formatter', async () => {
    installMetricDetailFetch(
      '1d',
      { unit: '%' },
      {
        latest_signal: {
          scan_config_id: null,
          scope_type: 'metric',
          scope_ref: 'metric-1',
          state: 'latest_scan',
          event_id: null,
          event_type_id: null,
          bucket: '2026-01-02T00:00:00Z',
          actual_count: 0.08,
          expected_count: 0.05,
          stddev: 0.01,
          z_score: 3,
          direction: 'spike',
        },
      },
    )
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    // The percent-aware formatter reached the chart: 0.08 → '8%'.
    expect(chart).toHaveAttribute('data-value-sample', '8%')
    // The latest-signal summary renders the stored fractions ×100 (a sentence
    // now, not a 4-up stat grid).
    const summary = screen.getByTestId('signal-summary')
    expect(summary.textContent).toMatch(/: 8%, 60% above the expected 5% \(/)
  })

  // Only '%' used to get a formatter, so a 0.0045 s latency
  // ticked and tooltipped as '0' and a '$' metric read '1,234 $' in the tooltip.
  it('formats a sub-1 non-percent metric on the axis and in the tooltip', async () => {
    installMetricDetailFetch('1d', { unit: 's' })
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-axis-small', '0.0045'))
    expect(chart).toHaveAttribute('data-tooltip-sample', '0.0045 s')
  })

  it('leads with the currency symbol in the tooltip of a $ metric', async () => {
    installMetricDetailFetch(
      '1d',
      { unit: '$' },
      {
        latest_signal: {
          scan_config_id: null,
          scope_type: 'metric',
          scope_ref: 'metric-1',
          state: 'latest_scan',
          event_id: null,
          event_type_id: null,
          bucket: '2026-01-02T00:00:00Z',
          actual_count: 1234,
          expected_count: 1000,
          stddev: 10,
          z_score: 3,
          direction: 'spike',
        },
      },
    )
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-tooltip-large', '$1,234'))
    // The signal summary spells the value the same way the tooltip does.
    const summary = screen.getByTestId('signal-summary')
    expect(summary.textContent).toMatch(/: \$1,234, 23% above the expected \$1,000 \(/)
  })

  it('labels the primary tab and card "Value" for the metric scope, not "Volume"', async () => {
    installMetricDetailFetch('1d')
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    // Catalog metrics (ratios/averages) are values, not volumes.
    expect(screen.getByRole('tab', { name: 'Value' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Value' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Volume' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Volume' })).not.toBeInTheDocument()
  })

  it('renders the Annotations card with metric-scope annotations', async () => {
    installMetricDetailFetch('1d', {}, {}, [metricAnnotationFixture()])
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    expect(screen.getByRole('heading', { name: 'Annotations' })).toBeInTheDocument()
    expect(await screen.findByText('v2.0 release')).toBeInTheDocument()
    expect(screen.getByText('(1)')).toBeInTheDocument()
  })

  it('creates a metric-scope annotation with scope_type metric and the metric id', async () => {
    const fetchSpy = installMetricDetailFetch('1d')
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    fireEvent.click(screen.getByRole('button', { name: 'New annotation' }))
    fireEvent.click(screen.getByRole('button', { name: /^Date and time: / }))
    fireEvent.change(await screen.findByLabelText('Date and time, time'), {
      target: { value: '10:00' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    fireEvent.change(screen.getByPlaceholderText('Label (e.g. v1.4 deploy)'), {
      target: { value: 'campaign launch' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create annotation' }))

    await waitFor(() => {
      const postCall = fetchSpy.mock.calls.find(
        ([callUrl, callInit]) =>
          String(callUrl).includes('/api/v1/projects/demo/annotations')
          && callInit?.method === 'POST',
      )
      expect(postCall).toBeDefined()
      const body = JSON.parse(String(postCall![1]?.body)) as Record<string, unknown>
      expect(body.scope_type).toBe('metric')
      expect(body.scope_ref).toBe('metric-1')
      expect(body.label).toBe('campaign launch')
    })
    // Confirmed, not only by a list growing below the fold. Today's
    // 10:00 is past the fixture's collected series, so the toast also says the
    // marker is parked on the newest bucket until the next collection.
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('Annotation added', {
      description: expect.stringMatching(/past the collected data, so it shows on the newest bucket/),
    }))
  })

  it('renders percent-metric breakdowns with the percent formatter and unit label', async () => {
    installMetricDetailFetch(
      '1d',
      { unit: '%' },
      {},
      [],
      {
        columns: ['platform'],
        selected_column: 'platform',
        series: [
          {
            breakdown_value: 'ios',
            is_other: false,
            total_value: 0.4,
            data: [metricSeriesPoint('2026-01-02T00:00:00Z', 0.08)],
          },
          {
            breakdown_value: 'android',
            is_other: false,
            total_value: 0.3,
            data: [metricSeriesPoint('2026-01-02T00:00:00Z', 0.05)],
          },
        ],
      },
    )
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    const breakdownsTab = screen.getByRole('tab', { name: /Breakdowns/i })
    fireEvent.pointerDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.click(breakdownsTab)

    const chart = await screen.findByTestId('multi-chart')
    expect(chart).toHaveAttribute('data-labels', 'ios|android')
    // The percent-aware formatter reached the breakdown chart (0.08 → '8%'),
    // and the tooltip label is the metric's unit — never 'events'.
    expect(chart).toHaveAttribute('data-value-sample', '8%')
    expect(chart).toHaveAttribute('data-series-label', '%')
  })

  it('shows the latest ratio value in the version legend instead of a summed total', async () => {
    installMetricDetailFetch('1d', {
      unit: '%',
      kind: 'fact',
      composition: 'ratio',
      app_version_column: 'app_version',
    })
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    const byVersionTab = screen.getByRole('tab', { name: /By version/i })
    fireEvent.pointerDown(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.click(byVersionTab)

    expect(await screen.findByText('latest value: 20%')).toBeInTheDocument()
    expect(screen.queryByText('30%')).not.toBeInTheDocument()
  })

  it('coaches the metric-scope Breakdowns empty state with an Edit metric link', async () => {
    installMetricDetailFetch('1d')
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')

    const breakdownsTab = screen.getByRole('tab', { name: /Breakdowns/i })
    fireEvent.pointerDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.click(breakdownsTab)

    // Metric-scope copy — no "event"/"scan" language, points at the metric settings.
    expect(
      await screen.findByText(/Add breakdown columns in the metric settings/i),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Edit metric/i })).toBeInTheDocument()
    // Event-scope copy must not leak into the metric scope.
    expect(
      screen.queryByText(/Edit this event and add a column/i),
    ).not.toBeInTheDocument()
  })

  it('renders the Definition card for a SQL metric with collapsed SQL that expands', async () => {
    installMetricDetailFetch('1d', {
      config: {
        metric_sql: 'SELECT day, dau FROM daily_users',
        time_column: 'day',
        value_column: 'dau',
      },
    })
    renderMetricDetail()

    expect(await screen.findByRole('heading', { name: 'Definition' })).toBeInTheDocument()
    // Kind chip + collection-interval meta chip.
    expect(screen.getByText('SQL')).toBeInTheDocument()
    expect(screen.getByText('Daily')).toBeInTheDocument()
    // Time/value column chips from the SQL config.
    expect(screen.getByText('day')).toBeInTheDocument()
    expect(screen.getByText('dau')).toBeInTheDocument()

    // The SQL itself is collapsed behind a "Show SQL" disclosure by default…
    // (The editor is a lazy chunk, so it can arrive a tick after the card.)
    const sql = await screen.findByDisplayValue('SELECT day, dau FROM daily_users')
    expect(sql).not.toBeVisible()
    // …and expands on click.
    fireEvent.click(screen.getByText('Show SQL'))
    expect(sql).toBeVisible()
    expect(sql).toHaveAttribute('readonly')
  })

  it('renders an event-composition ratio as "A ÷ B" with resolved event names', async () => {
    installMetricDetailFetch('1d', {
      kind: 'event_composition',
      composition: 'ratio',
      numerator_event_id: 'event-a',
      denominator_event_id: 'event-b',
    })
    renderMetricDetail()

    expect(await screen.findByRole('heading', { name: 'Definition' })).toBeInTheDocument()
    expect(screen.getByText('Event composition')).toBeInTheDocument()
    // Event ids resolve to names by id; joined by ÷.
    expect(await screen.findByText('checkout_completed')).toBeInTheDocument()
    expect(screen.getByText('session_started')).toBeInTheDocument()
    expect(screen.getByText('÷')).toBeInTheDocument()
  })
})
