import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Project } from '@/types'
import { DemoScenarioProvider } from '@/demo/DemoScenarioProvider'
import {
  buildChapterSteps,
  initialScenarioState,
  readScenarioState,
  writeScenarioState,
  type ScenarioState,
} from '@/demo/scenarioModel'
import { liveLoopState } from '@/demo/scenarioTestState'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { stopAllMetricCollectionWatches } from '@/hooks/useMetricCollectionWatcher'
import MonitoringDetailPage from './MonitoringDetailPage'
import { at } from '@/test/at'
import { personaAuth } from '@/test/persona'
import { SessionProject } from '@/test/PersonaProject'
import {
  errorResponse,
  installEventDetailFetch,
  installMetricDetailFetch,
  LocationProbe,
  metricAnnotationFixture,
  metricSeriesPoint,
  renderEventDetail,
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
  it('explains that collecting a fact metric refreshes all dependents in one batch', async () => {
    const fetchSpy = installMetricDetailFetch('1d', {
      kind: 'fact',
      composition: 'single',
      aggregation: 'count',
      fact_table_id: 'ft-1',
    })
    renderMetricDetail()

    const button = await screen.findByRole('button', { name: 'Recompute' })
    expect(button.getAttribute('title')).toMatch(
      /current warehouse data.*all dependent active metrics.*one batch/i,
    )
    fireEvent.click(button)

    await waitFor(() => {
      expect(fetchSpy.mock.calls.some(
        ([url, init]) =>
          String(url).endsWith('/api/v1/projects/demo/metrics/metric-1/collect')
          && init?.method === 'POST',
      )).toBe(true)
    })
    expect(screen.getByRole('button', { name: 'Recomputing…' })).toBeDisabled()
  })

  it('reports how many metrics the fact batch actually refreshes', async () => {
    // The batch is capped, so "all dependent metrics" could promise more than the
    // click started. The response says how many it got; the toast repeats it.
    toastSuccess.mockClear()
    installMetricDetailFetch('1d', {
      kind: 'fact',
      composition: 'single',
      aggregation: 'count',
      fact_table_id: 'ft-1',
    })
    renderMetricDetail()

    fireEvent.click(await screen.findByRole('button', { name: 'Recompute' }))

    await waitFor(() => {
      expect(toastSuccess).toHaveBeenCalledWith(expect.stringContaining('3 metrics'))
    })
  })

  it('refreshes every metric-series cache after a fact batch completes', async () => {
    installMetricDetailFetch(
      '1d',
      {
        kind: 'fact',
        composition: 'single',
        aggregation: 'count',
        fact_table_id: 'ft-1',
      },
      {},
      [],
      {},
      {},
      'success',
    )
    const { queryClient } = renderMetricDetail()
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')

    fireEvent.click(await screen.findByRole('button', { name: 'Recompute' }))

    await waitFor(() => {
      expect(invalidateSpy).toHaveBeenCalledWith({
        queryKey: ['monitoringMetrics', 'demo', 'metric'],
      })
    })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['metricDefinition', 'demo', 'metric-1'],
    })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['metrics-catalog', 'demo'] })
  })

  it('keeps an in-progress collect watch when the header actions unmount (canWrite flicker)', async () => {
    // The definition never settles (status stays null), so the watch keeps polling.
    installMetricDetailFetch('1d')
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const viewer: AuthContextValue = personaAuth('viewer')
    const tree = (auth: AuthContextValue | null) => (
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={auth}>
          <SessionProject session={auth}>
            <MemoryRouter initialEntries={['/p/demo/monitoring/metric/metric-1']}>
              <Routes>
                <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
              </Routes>
            </MemoryRouter>
          </SessionProject>
        </AuthContext.Provider>
      </QueryClientProvider>
    )
    const { rerender } = render(tree(null))

    const button = await screen.findByRole('button', { name: 'Collect now' })
    await waitFor(() => expect(button).toBeEnabled())
    fireEvent.click(button)
    expect(await screen.findByRole('button', { name: 'Collecting…' })).toBeDisabled()

    // The permission flickers: the header actions unmount, then come back.
    rerender(tree(viewer))
    expect(screen.queryByRole('button', { name: /Collect/ })).not.toBeInTheDocument()
    rerender(tree(null))

    // The watch lived on the page, so the run still reads as in progress.
    expect(await screen.findByRole('button', { name: 'Collecting…' })).toBeDisabled()
  })

  it('does not render breakdowns before the metric definition fixes the rollup', async () => {
    // Until the definition says "ratio", the rollup falls back to a sum; the
    // tab must wait instead of drawing summed values and then snapping.
    const fetchSpy = installMetricDetailFetch('1h', { kind: 'fact', composition: 'ratio', unit: '%' })
    const base = fetchSpy.getMockImplementation()!
    let releaseDefinition: () => void = () => {}
    const definitionGate = new Promise<void>(resolve => { releaseDefinition = resolve })
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).endsWith('/api/v1/projects/demo/metrics/metric-1')) await definitionGate
      return base(input, init)
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/monitoring/metric/metric-1?tab=breakdowns']}>
          <Routes>
            <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // The page waits in its own skeleton for the definition that titles it.
    expect(await screen.findByText('Loading metric…')).toBeInTheDocument()
    // Give the series a chance to land: the tab still has not asked for data.
    await waitFor(() =>
      expect(fetchSpy.mock.calls.some(([input]) => String(input).includes('/metrics/metric-1/series'))).toBe(true))
    expect(fetchSpy.mock.calls.some(([input]) => String(input).includes('/metrics/metric-1/breakdowns'))).toBe(false)

    releaseDefinition()
    await waitFor(() =>
      expect(fetchSpy.mock.calls.some(([input]) => String(input).includes('/metrics/metric-1/breakdowns'))).toBe(true))
  })

  it('does not render the Definition card outside the metric scope', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.queryByRole('heading', { name: 'Definition' })).not.toBeInTheDocument()
    expect(screen.queryByText('Show SQL')).not.toBeInTheDocument()
  })

  it('averages a ratio metric rolled up to days instead of summing it', async () => {
    installMetricDetailFetch('1h', { kind: 'fact', composition: 'ratio', unit: '%' })
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-points', '2'))
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'Days' }))

    // 10 and 20 in one day: the day reads 15, not 30.
    await waitFor(() => expect(screen.getByTestId('metrics-chart')).toHaveAttribute('data-first-count', '15'))
  })

  it('still sums an additive count metric rolled up to days', async () => {
    installMetricDetailFetch('1h', { kind: 'fact', aggregation: 'count' })
    renderMetricDetail()

    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-points', '2'))
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'Days' }))

    await waitFor(() => expect(screen.getByTestId('metrics-chart')).toHaveAttribute('data-first-count', '30'))
  })

  it('never fetches event types on a metric page', async () => {
    const fetchSpy = installMetricDetailFetch('1d')
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    expect(fetchSpy.mock.calls.some(([input]) => String(input).endsWith('/event-types'))).toBe(false)
  })

  // a deleted metric is not a failure to retry.
  it('says a missing metric was not found and links back to Metrics', async () => {
    const fetchSpy = installMetricDetailFetch('1d')
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).endsWith('/api/v1/projects/demo/metrics/metric-1')) return errorResponse(404)
      return base(input, init)
    })
    renderMetricDetail()

    expect(await screen.findByRole('heading', { name: 'Metric not found' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Back to Metrics/ })).toHaveAttribute('href', '/p/demo/metrics')
    expect(screen.queryByRole('button', { name: /Retry/ })).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('retries the failed metric definition from the page error', async () => {
    const fetchSpy = installMetricDetailFetch('1d')
    const base = fetchSpy.getMockImplementation()!
    let definitionCalls = 0
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).endsWith('/api/v1/projects/demo/metrics/metric-1')) {
        definitionCalls += 1
        if (definitionCalls === 1) return errorResponse()
      }
      return base(input, init)
    })
    renderMetricDetail()

    fireEvent.click(await screen.findByRole('button', { name: /Retry/ }))

    expect(await screen.findByRole('heading', { name: 'Daily Active Users' })).toBeInTheDocument()
    expect(definitionCalls).toBe(2)
  })

  it('keeps the range and granularity in the URL', async () => {
    const fetchSpy = installMetricDetailFetch('1h')
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/monitoring/metric/metric-1?range=30&gran=day']}>
          <Routes>
            <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
          </Routes>
          <LocationProbe />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    await screen.findByTestId('metrics-chart')
    // The link's range reached the request, and its granularity the control.
    const seriesUrl = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .find(url => url.includes('/metrics/metric-1/series'))
    const range = new URL(seriesUrl!, 'http://localhost').searchParams
    expect(new Date(range.get('to')!).getTime() - new Date(range.get('from')!).getTime())
      .toBe(30 * 24 * 60 * 60 * 1000)
    expect(screen.getByRole('combobox', { name: /time granularity/i })).toHaveTextContent('Days')
    expect(screen.getByRole('button', { name: '30d' })).toHaveAttribute('aria-pressed', 'true')

    // A change is written back, the other params kept.
    fireEvent.click(screen.getByRole('button', { name: '90d' }))
    await waitFor(() => {
      const params = new URLSearchParams(screen.getByTestId('location-search').textContent ?? '')
      expect(params.get('range')).toBe('90')
      expect(params.get('gran')).toBe('day')
    })
    // Back to the default: the param leaves the URL instead of spelling it out.
    fireEvent.click(screen.getByRole('button', { name: '7d' }))
    await waitFor(() =>
      expect(new URLSearchParams(screen.getByTestId('location-search').textContent ?? '').has('range')).toBe(false))
    // The same for granularity: Hours is the 7d default of a 1h metric.
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'Hours' }))
    await waitFor(() =>
      expect(new URLSearchParams(screen.getByTestId('location-search').textContent ?? '').has('gran')).toBe(false))
    expect(screen.getByRole('combobox', { name: /time granularity/i })).toHaveTextContent('Hours')
  })

  it('sends a neutral colour, names the time zone and caps the label', async () => {
    const fetchSpy = installMetricDetailFetch('1d')
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    fireEvent.click(screen.getByRole('button', { name: 'New annotation' }))
    // The design-system picker, not a native datetime-local input,
    // prefilled with now, so "we just deployed" is one field away.
    expect(screen.getByRole('button', { name: /^Date and time: / })).toHaveTextContent(
      /^\w{3} \d{1,2}, \d{4}, \d{1,2}:\d{2} [AP]M$/,
    )
    expect(document.querySelector('input[type="datetime-local"]')).toBeNull()
    // One wording for every form that takes local time (Expected windows says it too).
    expect(screen.getAllByText(/^Local time \(UTC/).length).toBeGreaterThan(0)
    expect(screen.queryByText(/Your local time/)).not.toBeInTheDocument()
    expect(screen.queryByText('YYYY-MM-DD HH:mm')).not.toBeInTheDocument()
    const label = screen.getByPlaceholderText('Label (e.g. v1.4 deploy)')
    expect(label).toHaveAttribute('maxLength', '200')

    fireEvent.change(label, { target: { value: 'deploy' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create annotation' }))

    await waitFor(() => {
      const postCall = fetchSpy.mock.calls.find(
        ([callUrl, callInit]) => String(callUrl).includes('/annotations') && callInit?.method === 'POST',
      )
      expect(postCall).toBeDefined()
      // Never the backend's red default, which is the anomaly colour.
      expect(JSON.parse(String(postCall![1]?.body)).color).toBe('var(--info)')
    })
  })

  it('confirms before deleting, and says a project-wide marker goes everywhere', async () => {
    const fetchSpy = installMetricDetailFetch('1d', {}, {}, [
      metricAnnotationFixture({ scope_type: null, scope_ref: null, label: 'Global freeze' }),
    ])
    renderMetricDetail()

    const actions = await screen.findByRole('button', { name: 'Actions for Global freeze' })
    const openDelete = async () => {
      fireEvent.keyDown(actions, { key: 'Enter' })
      fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }))
    }
    const deletes = () => fetchSpy.mock.calls.filter(([, callInit]) => callInit?.method === 'DELETE')

    await openDelete()
    expect(await screen.findByText('Delete project-wide annotation?')).toBeInTheDocument()
    expect(screen.getByText(/shown on every chart in this project/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByText('Delete project-wide annotation?')).not.toBeInTheDocument())
    expect(deletes()).toHaveLength(0)

    await openDelete()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(deletes()).toHaveLength(1))
  })

  it('says how many breakdown values the chart leaves out', async () => {
    installMetricDetailFetch('1d', {}, {}, [], {
      columns: ['country'],
      selected_column: 'country',
      series: Array.from({ length: 10 }, (_, index) => ({
        breakdown_value: `c${index}`,
        is_other: false,
        total_value: 10 - index,
        data: [metricSeriesPoint('2026-01-02T00:00:00Z', 10 - index)],
      })),
    })
    renderMetricDetail()

    await screen.findByTestId('metrics-chart')
    const breakdownsTab = screen.getByRole('tab', { name: /Breakdowns/i })
    fireEvent.mouseDown(breakdownsTab, { button: 0, ctrlKey: false })
    fireEvent.click(breakdownsTab)

    expect(await screen.findByText(/Showing the first 8 of 10 values/)).toBeInTheDocument()
    expect(screen.getByTestId('multi-chart').getAttribute('data-labels')?.split('|')).toHaveLength(8)
  })

  /**
   * The coached demo scenario. Rendered inside the REAL
   * provider: the persisted state is the only honest witness that the collect
   * the USER fired — not one of the demo tick's own — bound the scenario.
   */
  describe('coached demo scenario', () => {
    const SLUG = 'demo'
    const POLL_MS = 10
    const STEPS = buildChapterSteps(SLUG, 'live-loop', initialScenarioState())
    const COLLECT_INSTRUCTION = at(STEPS, 2).instruction

    function demoProject(overrides: Partial<Project> = {}): Project {
      return {
        id: 'p-1',
        name: 'Demo',
        slug: SLUG,
        created_at: '2026-07-01T00:00:00Z',
        updated_at: '2026-07-01T00:00:00Z',
        is_demo: true,
        generation_status: 'ready',
        ...overrides,
      } as Project
    }

    function collectMetricState(): ScenarioState {
      return liveLoopState('live-loop/collect-metric', {
        scan: { scanConfigId: 'sc-1', scanJobId: 'job-1', startedAt: Date.now() },
      })
    }

    function renderWithScenario(project: Project) {
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      return render(
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={['/p/demo/monitoring/metric/metric-1']}>
            <DemoScenarioProvider project={project} pollIntervalMs={POLL_MS}>
              <Routes>
                <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
              </Routes>
            </DemoScenarioProvider>
          </MemoryRouter>
        </QueryClientProvider>,
      )
    }

    const callouts = () => document.querySelectorAll('[data-demo-guide]')
    const collectButton = async () => {
      const button = await screen.findByRole('button', { name: /Collect now/ })
      await waitFor(() => expect(button).toBeEnabled())
      return button
    }

    afterEach(() => {
      window.localStorage.clear()
    })

    it('binds the scenario to this metric when the collect is accepted', async () => {
      writeScenarioState(SLUG, collectMetricState())
      // The definition never settles, so the step stays put for the assertion.
      installMetricDetailFetch('1d')
      renderWithScenario(demoProject())

      fireEvent.click(await collectButton())

      await waitFor(() => expect(readScenarioState(SLUG).chapters['live-loop']?.artifacts?.metricId).toBe('metric-1'))
    })

    it('marks Collect now while the collect step is the active one', async () => {
      writeScenarioState(SLUG, collectMetricState())
      installMetricDetailFetch('1d')
      renderWithScenario(demoProject())

      await collectButton()
      await waitFor(() => expect(screen.getAllByText(COLLECT_INSTRUCTION)).toHaveLength(1))
    })

    it('leaves a project that is not a demo untouched', async () => {
      writeScenarioState(SLUG, collectMetricState())
      installMetricDetailFetch('1d')
      renderWithScenario(demoProject({ is_demo: false }))

      fireEvent.click(await collectButton())

      // The collect still runs; the notify is inert and no mark is mounted.
      await waitFor(() => expect(screen.getByText('Collecting…')).toBeInTheDocument())
      expect(readScenarioState(SLUG).chapters['live-loop']?.artifacts?.metricId).toBeUndefined()
      expect(callouts()).toHaveLength(0)
      expect(screen.queryByText(COLLECT_INSTRUCTION)).not.toBeInTheDocument()
    })
  })
})
