import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Project } from '@/types'
import { stopAllMetricCollectionWatches } from '@/hooks/useMetricCollectionWatcher'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  dropToZeroSignal,
  errorResponse,
  installEventDetailFetch,
  metricPoint,
  mockJsonResponse,
  renderEventDetail,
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

afterEach(() => {
  // Collect watches are detached from the page, so one test's run must not
  // keep polling into the next. Unmount first: stopping a watch notifies every
  // mounted reader.
  cleanup()
  stopAllMetricCollectionWatches()
  vi.restoreAllMocks()
})

describe('MonitoringDetailPage on a demo still filling its history', () => {
  it('says the history is loading, just above the charts', async () => {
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
        return mockJsonResponse({ id: 'scan-1', app_version_column: null })
      }
      if (url.includes('/api/v1/projects/demo/annotations')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/properties')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events/event-1/health')) return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404, headers: { 'Content-Type': 'application/json' } })
      const ambient = matchAmbientGet(input, ['auth-status', 'dependencies', 'distribution-drifts', 'docs-backlinks', 'event-type-owners', 'implementation-tickets', 'members', 'planned-events', 'variable-drifts', 'property-drifts', 'properties', 'seasonality', 'top-movers', 'subscriptions'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderMonitoringPage('', {
      id: 'p-1',
      name: 'Demo',
      slug: 'demo',
      created_at: '2026-07-01T00:00:00Z',
      updated_at: '2026-07-01T00:00:00Z',
      is_demo: true,
      generation_status: 'ready',
      demo_history_status: 'filling',
      demo_history_progress: 25,
    } as Project)

    const notice = await screen.findByText('History is still loading.')
    const tabs = await screen.findByRole('tablist')
    // Above the tab strip, so it is read before the short line it explains.
    expect(notice.compareDocumentPosition(tabs) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(notice.closest('[data-slot="demo-history-fill-notice"]')).toHaveAttribute('role', 'status')
  })
})

describe('MonitoringDetailPage back affordance', () => {
  function installProjectTotalOnlyFetch() {
    return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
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
          data: [metricPoint('2026-01-01T05:00:00Z', 5)],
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
  }

  it('names Quality and the scope in the eyebrow of a project-total drilldown', async () => {
    // navigation.ts assigns /monitoring/project-total/ (and /monitoring/
    // event-type/) to Anomalies, under More › Quality. The eyebrow names the nav
    // group and the scope, as on every Quality page, in place of the separate back
    // button that sat above the header; it must never point the
    // reader at Events, where they had not been.
    installProjectTotalOnlyFetch()
    const { container } = renderMonitoringPage()

    // Titled for what it shows; the eyebrow still names the scope.
    await screen.findByRole('heading', { level: 1, name: 'Total volume' })
    expect(container.querySelector('[data-slot="page-eyebrow"]')).toHaveTextContent(
      'Quality · Project total',
    )
    expect(screen.queryByRole('button', { name: /back to/i })).toBeNull()
  })
})

describe('MonitoringDetailPage failures stay inside their tab', () => {
  it('shows a hero-shaped placeholder, not the generic header, while the event loads', async () => {
    const fetchSpy = installEventDetailFetch()
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).endsWith('/api/v1/projects/demo/events/event-1')) return new Promise<Response>(() => {})
      return base(input, init)
    })
    renderEventDetail()

    expect(await screen.findByRole('status', { name: 'Loading event' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Back to events/ })).not.toBeInTheDocument()
    expect(screen.queryByText('Monitoring detail for the selected event.')).not.toBeInTheDocument()
  })

  it('keeps the page when the Distribution endpoint fails', async () => {
    const fetchSpy = installEventDetailFetch()
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).includes('/distribution-drift')) return errorResponse()
      return base(input, init)
    })
    renderEventDetail('?tab=distribution')

    expect(await screen.findByText('Could not load distribution drift')).toBeInTheDocument()
    // The header, fields and the other tabs are all still there.
    expect(screen.getByRole('heading', { name: 'checkout_completed' })).toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Fields' })).toBeInTheDocument()
    expect(screen.queryByText('Failed to load monitoring details')).not.toBeInTheDocument()
  })

  it('says the breakdowns failed instead of claiming there are none', async () => {
    const fetchSpy = installEventDetailFetch()
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).includes('/metrics/breakdowns')) return errorResponse()
      return base(input, init)
    })
    renderEventDetail('?tab=breakdowns')

    expect(await screen.findByText('Could not load breakdowns')).toBeInTheDocument()
    expect(screen.queryByText('No breakdown groups yet')).not.toBeInTheDocument()
  })

  it('says the change history failed instead of "No recent changes"', async () => {
    const fetchSpy = installEventDetailFetch()
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).includes('/events/event-1/history')) return errorResponse()
      return base(input, init)
    })
    renderEventDetail()

    expect(await screen.findByText('Could not load recent activity')).toBeInTheDocument()
    expect(screen.queryByText('No recent changes')).not.toBeInTheDocument()
  })

  it('writes the breakdown value filter to the URL', async () => {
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
        ],
      },
    })
    renderEventDetail('?tab=breakdowns&value=android')

    // The link's filter is applied on arrival…
    await waitFor(() =>
      expect(screen.getByTestId('multi-chart')).toHaveAttribute('data-labels', 'android'))
    // …and a change is written back.
    fireEvent.click(screen.getByRole('button', { name: 'Toggle ios' }))
    await waitFor(() => {
      const params = new URLSearchParams(screen.getByTestId('location-search').textContent ?? '')
      expect(params.getAll('value')).toEqual(['android', 'ios'])
      expect(params.get('tab')).toBe('breakdowns')
    })
  })
})

describe('MonitoringDetailPage deep links', () => {
  it('opens the tab and the breakdown column the link names', async () => {
    const fetchSpy = installEventDetailFetch({
      breakdowns: {
        event_id: 'event-1',
        scan_config_id: 'scan-1',
        interval: '1h',
        columns: ['platform', 'screen'],
        selected_column: 'screen',
        series: [
          {
            breakdown_value: 'spot',
            is_other: false,
            total_count: 12000,
            data: [metricPoint('2026-01-02T00:00:00Z', 12000)],
            parity_anomalies: [],
          },
        ],
      },
    })
    renderEventDetail('?tab=breakdowns&column=screen')
    await screen.findByRole('heading', { name: 'checkout_completed' })

    // No click: the link IS the navigation, which is the whole point of
    // pointing a field value at the split that answers for it.
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /Breakdowns/i })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    )
    await waitFor(() =>
      expect(
        fetchSpy.mock.calls.some(([input]) => {
          const url = String(input)
          return url.includes('/events/event-1/metrics/breakdowns') && url.includes('column=screen')
        }),
      ).toBe(true),
    )
  })

  it('falls back to volume when the link names a tab this scope has no trigger for', async () => {
    // The scan carries no app_version_column, so there is no "By version" tab
    // to land on. Before the URL could pick a tab only `versions` needed this
    // guard; now any of the five can be asked for by a stale or hand-edited
    // link, and a value with no trigger leaves the reader on a blank page.
    installEventDetailFetch()
    renderEventDetail('?tab=versions')
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.queryByRole('tab', { name: /By version/i })).not.toBeInTheDocument()
    expect(screen.getAllByRole('tab')[0]).toHaveAttribute('aria-selected', 'true')
  })
})

describe('Event implementation tickets', () => {
  const TICKET = {
    id: 'ticket-1',
    project_id: 'p-1',
    branch_id: 'branch-1',
    tracker_type: 'jira',
    external_id: '10042',
    external_key: 'ENG-42',
    external_url: 'https://example.atlassian.net/browse/ENG-42',
    status: 'open',
    summary: 'Implement checkout-v2',
    event_ids: ['event-1'],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    closed_at: null,
  }

  it('links every ticket that named the event', async () => {
    installEventDetailFetch({ tickets: [TICKET, { ...TICKET, id: 'ticket-2', external_key: 'ENG-9', status: 'closed' }] })
    renderEventDetail()

    expect(await screen.findByText('Implementation tickets')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /ENG-42/ })).toHaveAttribute(
      'href',
      'https://example.atlassian.net/browse/ENG-42',
    )
    expect(screen.getByRole('link', { name: /ENG-9/ })).toBeInTheDocument()
    expect(screen.getByText('Done')).toBeInTheDocument()
  })

  it('shows no card at all when nothing named the event', async () => {
    // Hidden, not empty: rows exist only where the tracker is on and a branch
    // merged, so an empty card would be noise on nearly every event.
    installEventDetailFetch({ tickets: [] })
    renderEventDetail()

    await screen.findByText('Metric breakdowns')
    expect(screen.queryByText('Implementation tickets')).not.toBeInTheDocument()
  })
})

describe('MonitoringDetailPage when a refresh fails', () => {
  const signal = {
    ...dropToZeroSignal(),
    scope_type: 'event',
    scope_ref: 'event-1',
    event_id: 'event-1',
  }

  /** The event page, with a switch that makes the named requests fail. */
  function installFailing() {
    const fetchSpy = installEventDetailFetch({ latestSignal: signal })
    const base = fetchSpy.getMockImplementation()!
    const failing = { pattern: null as RegExp | null }
    fetchSpy.mockImplementation(async (input, init) =>
      failing.pattern?.test(String(input)) ? errorResponse(502) : base(input, init))
    return failing
  }

  it('keeps the page and a half-written annotation when every refetch fails', async () => {
    const failing = installFailing()
    const { queryClient } = renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })
    fireEvent.click(await screen.findByRole('button', { name: 'New annotation' }))
    fireEvent.change(screen.getByPlaceholderText('Label (e.g. v1.4 deploy)'), {
      target: { value: 'deploy 5.2' },
    })

    failing.pattern = /./
    await act(() => queryClient.refetchQueries())

    expect(await screen.findByText('Could not refresh this event. Showing older data.')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'checkout_completed' })).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Label (e.g. v1.4 deploy)')).toHaveValue('deploy 5.2')
    expect(screen.queryByText('Could not load this event')).not.toBeInTheDocument()
  })

  it('shows a failed range change in the chart area and keeps the verdict note', async () => {
    const failing = installFailing()
    renderEventDetail()
    const card = await screen.findByTestId('signal-verdict-card')
    fireEvent.click(within(card).getByRole('button', { name: 'Real issue' }))
    fireEvent.change(within(card).getByRole('textbox'), { target: { value: 'checking' } })

    failing.pattern = /\/events\/event-1\/metrics\?/
    fireEvent.click(screen.getAllByRole('button', { name: '90d' })[0]!)

    expect(await screen.findByText('Could not load this chart')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'checkout_completed' })).toBeInTheDocument()
    expect(within(screen.getByTestId('signal-verdict-card')).getByRole('textbox')).toHaveValue('checking')
  })

  it.each(['event', 'project-total'])(
    'reports a failed first load on the heatmap tab of a %s page',
    async scope => {
      const fetchSpy = installEventDetailFetch()
      const base = fetchSpy.getMockImplementation()!
      fetchSpy.mockImplementation(async (input, init) => {
        const url = String(input)
        if (/\/metrics\/total|\/events\/event-1\/metrics\?/.test(url)) return errorResponse(502)
        return base(input, init)
      })
      if (scope === 'event') renderEventDetail('?tab=heatmap')
      else renderMonitoringPage('?tab=heatmap')

      expect(await screen.findByText('Could not load the heatmap')).toBeInTheDocument()
      expect(screen.queryByText('No scan for this scope yet')).not.toBeInTheDocument()
    },
  )

  it('stops the event KPI strip waiting when the series fails on first load', async () => {
    const failing = installFailing()
    failing.pattern = /\/events\/event-1\/metrics\?/
    renderEventDetail()

    await screen.findByRole('heading', { name: 'checkout_completed' })
    await waitFor(() => expect(screen.getAllByTitle('Could not load')).toHaveLength(2))
    for (const stat of screen.getAllByTitle('Could not load')) expect(stat).toHaveTextContent('—')
  })

  it('does not call the history empty while it is still loading', async () => {
    const fetchSpy = installEventDetailFetch()
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) =>
      String(input).includes('/events/event-1/history')
        ? new Promise<Response>(() => {})
        : base(input, init))
    renderEventDetail()

    expect(await screen.findByRole('status', { name: 'Loading recent activity' })).toBeInTheDocument()
    expect(screen.queryByText('No recent changes')).not.toBeInTheDocument()
  })

  it('opens the annotation form again after Cancel, and not on coming back to the tab', async () => {
    installEventDetailFetch({ latestSignal: signal })
    renderEventDetail()
    const annotate = await screen.findByRole('button', { name: 'Annotate' })
    const form = () => screen.queryByPlaceholderText('Label (e.g. v1.4 deploy)')

    fireEvent.click(annotate)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    expect(form()).not.toBeInTheDocument()
    fireEvent.click(annotate)
    expect(form()).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.mouseDown(screen.getByRole('tab', { name: /Heatmap/ }))
    fireEvent.mouseDown(screen.getByRole('tab', { name: /Volume/ }))
    await screen.findByRole('button', { name: 'New annotation' })
    expect(form()).not.toBeInTheDocument()
  })
})

describe('MonitoringDetailPage tabs when a refresh fails', () => {
  it.each([
    {
      tab: 'breakdowns',
      url: '/metrics/breakdowns',
      notice: 'Could not refresh breakdowns. Showing older data.',
      body: {
        event_id: 'event-1',
        scan_config_id: 'scan-1',
        interval: '1h',
        columns: ['platform'],
        selected_column: 'platform',
        series: [{
          breakdown_value: 'ios',
          is_other: false,
          total_count: 60,
          data: [metricPoint('2026-01-02T00:00:00Z', 10)],
          parity_anomalies: [],
        }],
      },
    },
    {
      tab: 'distribution',
      url: '/distribution-drift',
      notice: 'Could not refresh distribution drift. Showing older data.',
      body: {
        fields: ['platform'],
        data: [{
          bucket: '2026-01-02T00:00:00Z',
          field_name: 'platform',
          id: 'drift-1',
          psi: 0.3,
          chi_square: 1,
          band: 'significant',
          baseline_total: 100,
          current_total: 100,
          top_movers: [],
        }],
      },
    },
  ])('keeps the loaded $tab chart under a notice', async ({ tab, url, notice, body }) => {
    const fetchSpy = installEventDetailFetch()
    const base = fetchSpy.getMockImplementation()!
    let failing = false
    fetchSpy.mockImplementation(async (input, init) => {
      if (!String(input).includes(url)) return base(input, init)
      return failing ? errorResponse(502) : mockJsonResponse(body)
    })
    const { queryClient } = renderEventDetail(`?tab=${tab}`)
    const panel = await screen.findByRole('tabpanel')
    await waitFor(() => expect(within(panel).getAllByText(/ios|platform/).length).toBeGreaterThan(0))

    failing = true
    await act(() => queryClient.refetchQueries())

    expect(await screen.findByText(notice)).toBeInTheDocument()
    expect(within(panel).getAllByText(/ios|platform/).length).toBeGreaterThan(0)
    expect(within(panel).queryByRole('alert')).not.toBeInTheDocument()
  })
})
