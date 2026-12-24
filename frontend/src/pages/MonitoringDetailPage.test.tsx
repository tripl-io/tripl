import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { stopAllMetricCollectionWatches } from '@/hooks/useMetricCollectionWatcher'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  errorResponse,
  metricPoint,
  mockJsonResponse,
  renderMonitoringPage,
} from '@/test/monitoringDetail.test-helpers'

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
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

function appVersionResponse(scanConfigId: string) {
  return {
    scan_config_id: scanConfigId,
    scope_type: 'project_total',
    scope_ref: scanConfigId,
    event_id: null,
    event_type_id: null,
    app_version_column: 'app_version',
    interval: '1h',
    latest_version: '2.10.0',
    versions: [
      { version: '2.10.0', is_other: false, is_latest: true, is_active: true },
      { version: '2.9.0', is_other: false, is_latest: false, is_active: true },
      { version: 'Other', is_other: true, is_latest: false, is_active: false },
    ],
    series: [
      {
        version: '2.10.0',
        is_other: false,
        is_latest: true,
        is_active: true,
        total_count: 120,
        data: [metricPoint('2026-01-02T00:00:00Z', 120)],
      },
      {
        version: '2.9.0',
        is_other: false,
        is_latest: false,
        is_active: true,
        total_count: 80,
        data: [metricPoint('2026-01-02T00:00:00Z', 80)],
      },
      {
        version: 'Other',
        is_other: true,
        is_latest: false,
        is_active: false,
        total_count: 10,
        data: [metricPoint('2026-01-02T00:00:00Z', 10)],
      },
    ],
  }
}

// Same shape, but the SemVer-newest release (2.10.0) has NOT taken a real share
// of traffic yet (is_active=false): the backend still reports it as is_latest via
// the raw-SemVer-max fallback, so the page must treat it as a pre-release rather
// than the primary rolled-out "latest".
function appVersionPreReleaseResponse(scanConfigId: string) {
  return {
    ...appVersionResponse(scanConfigId),
    versions: [
      { version: '2.10.0', is_other: false, is_latest: true, is_active: false },
      { version: '2.9.0', is_other: false, is_latest: false, is_active: true },
      { version: 'Other', is_other: true, is_latest: false, is_active: false },
    ],
    series: [
      {
        version: '2.10.0',
        is_other: false,
        is_latest: true,
        is_active: false,
        total_count: 4,
        data: [metricPoint('2026-01-02T00:00:00Z', 4)],
      },
      {
        version: '2.9.0',
        is_other: false,
        is_latest: false,
        is_active: true,
        total_count: 180,
        data: [metricPoint('2026-01-02T00:00:00Z', 180)],
      },
      {
        version: 'Other',
        is_other: true,
        is_latest: false,
        is_active: false,
        total_count: 10,
        data: [metricPoint('2026-01-02T00:00:00Z', 10)],
      },
    ],
  }
}

function appVersionPreReleaseAdoptionResponse(scanConfigId: string) {
  return {
    ...appVersionPreReleaseResponse(scanConfigId),
    totals: [{ bucket: '2026-01-02T00:00:00Z', count: 194 }],
  }
}

function appVersionAdoptionResponse(scanConfigId: string) {
  return {
    ...appVersionResponse(scanConfigId),
    totals: [{ bucket: '2026-01-02T00:00:00Z', count: 210 }],
  }
}


afterEach(() => {
  // Collect watches are detached from the page, so one test's run must not
  // keep polling into the next. Unmount first: stopping a watch notifies every
  // mounted reader.
  cleanup()
  stopAllMetricCollectionWatches()
  vi.restoreAllMocks()
})

describe('MonitoringDetailPage app-version view', () => {
  it('renders semver-ordered version charts and filters to latest', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/metrics/total')) {
        return mockJsonResponse({
          scope: 'project_total',
          scan_config_id: 'scan-1',
          event_id: null,
          event_type_id: null,
          interval: '1h',
          latest_signal: null,
          data: [metricPoint('2026-01-02T00:00:00Z', 210)],
          forecast: [],
        })
      }
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) {
        return mockJsonResponse({ id: 'scan-1', app_version_column: 'app_version' })
      }
      if (url.includes('/api/v1/projects/demo/annotations')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/scans/scan-1/app-versions')) {
        return mockJsonResponse(appVersionResponse('scan-1'))
      }
      if (url.includes('/api/v1/projects/demo/scans/scan-1/version-adoption')) {
        return mockJsonResponse(appVersionAdoptionResponse('scan-1'))
      }
      if (url.includes('/api/v1/projects/demo/scans/scan-1/release-regressions')) {
        return mockJsonResponse({
          scan_config_id: 'scan-1',
          app_version_column: 'app_version',
          latest_version: '2.10.0',
          items: [],
        })
      }

      if (url.includes('/api/v1/projects/demo/events/event-1/properties')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/health')) return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404, headers: { 'Content-Type': 'application/json' } })
      const ambient = matchAmbientGet(input, ['auth-status', 'dependencies', 'distribution-drifts', 'docs-backlinks', 'event-type-owners', 'implementation-tickets', 'members', 'planned-events', 'variable-drifts', 'property-drifts', 'properties', 'seasonality', 'top-movers', 'subscriptions'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderMonitoringPage()

    const byVersionTab = await screen.findByRole('tab', { name: /By version/i })
    fireEvent.pointerDown(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.click(byVersionTab)

    expect(await screen.findByText('latest 2.10.0')).toBeInTheDocument()
    expect(screen.getAllByText(/of scan/).length).toBeGreaterThan(0)
    await waitFor(() => {
      const charts = screen.getAllByTestId('multi-chart')
      expect(charts[0]).toHaveAttribute('data-labels', '2.10.0 · latest|2.9.0|Other')
      expect(charts[1]).toHaveAttribute('data-labels', '2.10.0 · latest|2.9.0|Other')
    })

    fireEvent.click(screen.getByRole('button', { name: 'Latest' }))

    await waitFor(() => {
      const charts = screen.getAllByTestId('multi-chart')
      expect(charts[0]).toHaveAttribute('data-labels', '2.10.0 · latest')
      expect(charts[1]).toHaveAttribute('data-labels', '2.10.0 · latest')
    })
  })

  it('treats a non-active SemVer-newest version as a pre-release, not the primary latest', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/metrics/total')) {
        return mockJsonResponse({
          scope: 'project_total',
          scan_config_id: 'scan-1',
          event_id: null,
          event_type_id: null,
          interval: '1h',
          latest_signal: null,
          data: [metricPoint('2026-01-02T00:00:00Z', 194)],
          forecast: [],
        })
      }
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) {
        return mockJsonResponse({ id: 'scan-1', app_version_column: 'app_version' })
      }
      if (url.includes('/api/v1/projects/demo/annotations')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/scans/scan-1/app-versions')) {
        return mockJsonResponse(appVersionPreReleaseResponse('scan-1'))
      }
      if (url.includes('/api/v1/projects/demo/scans/scan-1/version-adoption')) {
        return mockJsonResponse(appVersionPreReleaseAdoptionResponse('scan-1'))
      }
      if (url.includes('/api/v1/projects/demo/scans/scan-1/release-regressions')) {
        return mockJsonResponse({
          scan_config_id: 'scan-1',
          app_version_column: 'app_version',
          latest_version: '2.9.0',
          items: [],
        })
      }

      if (url.includes('/api/v1/projects/demo/events/event-1/properties')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/health')) return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404, headers: { 'Content-Type': 'application/json' } })
      const ambient = matchAmbientGet(input, ['auth-status', 'dependencies', 'distribution-drifts', 'docs-backlinks', 'event-type-owners', 'implementation-tickets', 'members', 'planned-events', 'variable-drifts', 'property-drifts', 'properties', 'seasonality', 'top-movers', 'subscriptions'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderMonitoringPage()

    const byVersionTab = await screen.findByRole('tab', { name: /By version/i })
    fireEvent.pointerDown(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.mouseDown(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.pointerUp(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.mouseUp(byVersionTab, { button: 0, ctrlKey: false })
    fireEvent.click(byVersionTab)

    // Header badge reads "pre-release 2.10.0", NOT the primary "latest 2.10.0".
    expect(await screen.findByText('pre-release 2.10.0')).toBeInTheDocument()
    expect(screen.getAllByText(/of scan/).length).toBeGreaterThan(0)
    expect(screen.queryByText('latest 2.10.0')).not.toBeInTheDocument()

    // The chart series labels the newest release "· pre-release" rather than "· latest".
    await waitFor(() => {
      const charts = screen.getAllByTestId('multi-chart')
      expect(charts[0]).toHaveAttribute('data-labels', '2.10.0 · pre-release|2.9.0|Other')
    })

    // The Latest filter carries a warning affordance (pre-release / low traffic).
    expect(screen.getByRole('button', { name: 'Latest' })).toHaveAttribute(
      'title',
      'The newest release is a pre-release with little traffic — not yet rolled out.',
    )
  })

  it('hides the tab when the scan has no app version column', async () => {
    const calls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      calls.push(url)

      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/metrics/total')) {
        return mockJsonResponse({
          scope: 'project_total',
          scan_config_id: 'scan-1',
          event_id: null,
          event_type_id: null,
          interval: '1h',
          latest_signal: null,
          data: [metricPoint('2026-01-02T00:00:00Z', 210)],
          forecast: [],
        })
      }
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

    renderMonitoringPage()

    await waitFor(() => {
      expect(calls.some(url => url.endsWith('/api/v1/projects/demo/scans/scan-1'))).toBe(true)
    })
    expect(screen.queryByRole('tab', { name: /By version/i })).not.toBeInTheDocument()
    expect(calls.some(url => url.includes('/app-versions'))).toBe(false)
    expect(calls.some(url => url.includes('/version-adoption'))).toBe(false)
  })
})

describe('MonitoringDetailPage volume granularity follows range', () => {
  // Radix Select drives selection through pointer capture, which jsdom omits.
  beforeAll(() => {
    if (!Element.prototype.hasPointerCapture) {
      Element.prototype.hasPointerCapture = () => false
    }
    if (!Element.prototype.releasePointerCapture) {
      Element.prototype.releasePointerCapture = () => {}
    }
  })

  // Three project-total points that bucket to distinct counts per granularity:
  //   hour -> 3 buckets, day -> 2 (the two 2026-01-01 points merge),
  //   week -> 1 (all three land in the epoch-anchored 2026-01-01 week).
  function installProjectTotalFetch(
    forecast: Array<{ bucket: string; expected_count: number; stddev: number }> = [],
    interval = '1h',
  ) {
    return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/metrics/total')) {
        return mockJsonResponse({
          scope: 'project_total',
          scan_config_id: 'scan-1',
          event_id: null,
          event_type_id: null,
          interval,
          latest_signal: null,
          data: [
            metricPoint('2026-01-01T05:00:00Z', 5),
            metricPoint('2026-01-01T18:00:00Z', 7),
            metricPoint('2026-01-02T10:00:00Z', 3),
          ],
          forecast,
          sigma_threshold: 6,
        })
      }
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
  }

  // Each range change refetches (no placeholderData) and remounts the chart, so
  // always re-query the testid rather than holding a stale node reference.
  const chartPoints = () => screen.getByTestId('metrics-chart').getAttribute('data-points')
  const chartForecastCount = () => screen.getByTestId('metrics-chart').getAttribute('data-forecast-count')

  it('hands the chart the sigma threshold the payload serves', async () => {
    installProjectTotalFetch()
    renderMonitoringPage()

    // 6, not undefined: dropping `sigmaThreshold={metrics?.sigma_threshold}`
    // from the render site sends the band back to the chart's default of 4.
    const chart = await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chart).toHaveAttribute('data-sigma-threshold', '6'))
  })

  it('defaults to 7d hours and follows later range changes', async () => {
    const fetchSpy = installProjectTotalFetch()
    renderMonitoringPage()

    await screen.findByTestId('metrics-chart')
    // Initial 7d default: hourly buckets, so every point stays distinct.
    await waitFor(() => expect(chartPoints()).toBe('3'))
    const initialMetricsUrl = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .find(url => url.includes('/api/v1/projects/demo/metrics/total'))
    expect(initialMetricsUrl).toBeDefined()
    const initialRange = new URL(initialMetricsUrl!, 'http://localhost').searchParams
    const initialFrom = new Date(initialRange.get('from')!).getTime()
    const initialTo = new Date(initialRange.get('to')!).getTime()
    expect(initialTo - initialFrom).toBe(7 * 24 * 60 * 60 * 1000)

    // 30d: daily buckets, so the two 2026-01-01 points collapse.
    fireEvent.click(screen.getByRole('button', { name: '30d' }))
    await waitFor(() => expect(chartPoints()).toBe('2'))

    // 90d: weekly buckets, all three points collapse into one.
    fireEvent.click(screen.getByRole('button', { name: '90d' }))
    await waitFor(() => expect(chartPoints()).toBe('1'))

    // 7d: hourly buckets, every point is its own bucket.
    fireEvent.click(screen.getByRole('button', { name: '7d' }))
    await waitFor(() => expect(chartPoints()).toBe('3'))
  })

  it('keeps a manual granularity override sticky across range changes', async () => {
    installProjectTotalFetch()
    renderMonitoringPage()

    await screen.findByTestId('metrics-chart')
    await waitFor(() => expect(chartPoints()).toBe('3'))

    // Manually override the 7d hourly default to Days.
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'Days' }))
    await waitFor(() => expect(chartPoints()).toBe('2'))

    // Changing the range must NOT reset the override back to a range default:
    // 90d would default to weekly (1 point), but the sticky override keeps 2.
    fireEvent.click(screen.getByRole('button', { name: '90d' }))
    await waitFor(() => expect(chartPoints()).toBe('2'))
  })

  it('only renders a forecast at the native collection granularity', async () => {
    installProjectTotalFetch([
      {
        bucket: '2026-01-02T11:00:00Z',
        expected_count: 4,
        stddev: 1,
      },
    ])
    renderMonitoringPage()

    await screen.findByTestId('metrics-chart')
    // The 7d default keeps native hourly buckets and their one-hour forecast.
    await waitFor(() => expect(chartForecastCount()).toBe('1'))

    // The 30d preset rolls hourly actuals into days. A one-hour forecast is not
    // a forecast for the whole day and must not be appended to that series.
    fireEvent.click(screen.getByRole('button', { name: '30d' }))
    await waitFor(() => expect(chartForecastCount()).toBe('0'))

    fireEvent.click(screen.getByRole('button', { name: '90d' }))
    await waitFor(() => expect(chartForecastCount()).toBe('0'))

    // Back at 7d a manual "Hours" pick is the native granularity again.
    fireEvent.click(screen.getByRole('button', { name: '7d' }))
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'Days' }))
    await waitFor(() => expect(chartForecastCount()).toBe('0'))
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'Hours' }))
    await waitFor(() => expect(chartForecastCount()).toBe('1'))
  })

  it('refuses a granularity that would draw too many points over the range', async () => {
    installProjectTotalFetch([], '6h')
    renderMonitoringPage()
    await screen.findByTestId('metrics-chart')

    // 90 days of hourly buckets is 2,160 points per series: not offered for a
    // series collected every 6 hours (its own 6 hours always is).
    fireEvent.click(screen.getByRole('button', { name: '90d' }))
    fireEvent.click(screen.getByRole('combobox', { name: /time granularity/i }))
    expect(await screen.findByRole('option', { name: 'Hours' })).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('option', { name: '6 hours' })).not.toHaveAttribute('aria-disabled')
  })

  it('bumps a sticky fine pick coarser when the range grows', async () => {
    installProjectTotalFetch([], '6h')
    renderMonitoringPage('?gran=15min&range=90')

    await screen.findByTestId('metrics-chart')
    // Clamped to 6 hours, the finest that fits 90d: the three points stay apart.
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: /time granularity/i })).toHaveTextContent('6 hours'))
    expect(chartPoints()).toBe('3')
  })

  it('bumps a sticky fine pick only as far as the native granularity', async () => {
    installProjectTotalFetch()
    renderMonitoringPage('?gran=15min&range=90')

    await screen.findByTestId('metrics-chart')
    // The hourly series' own granularity is always allowed, so 15 min settles
    // on Hours rather than jumping past it to 6 hours.
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: /time granularity/i })).toHaveTextContent('Hours'))
  })

  it('always offers a 15 min series its native granularity, forecast included', async () => {
    // The smallest preset is 7d, where 15 min is 672 points — over the cap. A
    // 15 min scan used to be unreadable at its own resolution anywhere, and so
    // was its forecast, which only renders at the native granularity.
    installProjectTotalFetch([{ bucket: '2026-01-02T10:15:00Z', expected_count: 4, stddev: 1 }], '15m')
    renderMonitoringPage('?gran=15min')

    await screen.findByTestId('metrics-chart')
    const control = () => screen.getByRole('combobox', { name: /time granularity/i })
    await waitFor(() => expect(control()).toHaveTextContent('15 min'))
    expect(chartForecastCount()).toBe('1')

    // Not clamped at 90d either: the native pick is exempt from the cap...
    fireEvent.click(screen.getByRole('button', { name: '90d' }))
    await waitFor(() => expect(chartForecastCount()).toBe('1'))
    expect(control()).toHaveTextContent('15 min')
    fireEvent.click(control())
    expect(await screen.findByRole('option', { name: '15 min' })).not.toHaveAttribute('aria-disabled')
    // ...while a non-native pick over it is still refused.
    expect(screen.getByRole('option', { name: 'Hours' })).toHaveAttribute('aria-disabled', 'true')
  })
})

describe('MonitoringDetailPage By version tab when a refresh fails', () => {
  it('keeps both version charts and the regressions under their notices', async () => {
    let failing = false
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/metrics/total')) {
        return mockJsonResponse({
          scope: 'project_total',
          scan_config_id: 'scan-1',
          event_id: null,
          event_type_id: null,
          interval: '1h',
          latest_signal: null,
          data: [metricPoint('2026-01-02T00:00:00Z', 210)],
          forecast: [],
        })
      }
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) {
        return mockJsonResponse({ id: 'scan-1', app_version_column: 'app_version' })
      }
      if (url.includes('/api/v1/projects/demo/annotations')) return mockJsonResponse([])
      if (url.includes('/scans/scan-1/app-versions')) {
        return failing ? errorResponse(502) : mockJsonResponse(appVersionResponse('scan-1'))
      }
      if (url.includes('/scans/scan-1/version-adoption')) {
        return failing ? errorResponse(502) : mockJsonResponse(appVersionAdoptionResponse('scan-1'))
      }
      if (url.includes('/scans/scan-1/release-regressions')) {
        return failing ? errorResponse(502) : mockJsonResponse({
          scan_config_id: 'scan-1',
          app_version_column: 'app_version',
          latest_version: '2.10.0',
          items: [],
          comparability: [],
        })
      }
      if (url.includes('/api/v1/projects/demo/events/event-1/properties')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/health')) return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404, headers: { 'Content-Type': 'application/json' } })
      const ambient = matchAmbientGet(input, ['auth-status', 'dependencies', 'distribution-drifts', 'docs-backlinks', 'event-type-owners', 'implementation-tickets', 'members', 'planned-events', 'variable-drifts', 'property-drifts', 'properties', 'seasonality', 'top-movers', 'subscriptions'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    const { queryClient } = renderMonitoringPage('?tab=versions')
    await waitFor(() => expect(screen.getAllByTestId('multi-chart')).toHaveLength(2))

    failing = true
    await act(() => queryClient.refetchQueries())

    expect(await screen.findByText('Could not refresh version metrics. Showing older data.')).toBeInTheDocument()
    expect(screen.getByText('Could not refresh version adoption. Showing older data.')).toBeInTheDocument()
    expect(screen.getByText('Could not refresh release regressions. Showing older data.')).toBeInTheDocument()
    expect(screen.getAllByTestId('multi-chart')).toHaveLength(2)
  })
})
