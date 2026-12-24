import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { useSectionAnchor } from './monitoring/useSectionAnchor'
import { stopAllMetricCollectionWatches } from '@/hooks/useMetricCollectionWatcher'
import {
  eventFixture,
  installEventDetailFetch,
  renderEventDetail,
} from '@/test/monitoringDetail.test-helpers'

const { anchorCalls } = vi.hoisted(() => ({
  anchorCalls: [] as Array<[unknown, { smooth?: boolean; isPending?: () => boolean } | undefined]>,
}))
// Records every anchor call and runs the real hook underneath.
vi.mock('./monitoring/useSectionAnchor', async importOriginal => {
  const actual = await importOriginal<{ useSectionAnchor: typeof useSectionAnchor }>()
  const { useCallback } = await import('react')
  return {
    useSectionAnchor: () => {
      const real = actual.useSectionAnchor()
      const realAnchor = real.anchor
      const anchor = useCallback<typeof realAnchor>((getTarget, options) => {
        anchorCalls.push([getTarget, options])
        return realAnchor(getTarget, options)
      }, [realAnchor])
      return { ...real, anchor }
    },
  }
})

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

describe('MonitoringDetailPage event-detail header and semantics', () => {
  it('uses the shared page header, with no second in-page breadcrumb', async () => {
    installEventDetailFetch()
    const { container } = renderEventDetail()
    const heading = await screen.findByRole('heading', { level: 1, name: 'checkout_completed' })

    // The top bar already carries "Events › <name>"; the in-page trail
    // under it repeated that 120px lower.
    expect(screen.queryByRole('navigation', { name: 'Breadcrumb' })).not.toBeInTheDocument()
    // The eyebrow names the nav group and the collection instead.
    expect(container.querySelector('[data-slot="page-eyebrow"]')).toHaveTextContent('Events · Event')
    // A display name, set in the page title's sans, not mono.
    expect(heading).not.toHaveClass('mono')
    // The KPI strip sits in the header's stats slot.
    expect(
      container.querySelector('[data-slot="page-stats"] [data-slot="mini-stat-strip"]'),
    ).not.toBeNull()
  })

  it('explains the empty 24h metrics instead of rendering a bare dash', async () => {
    installEventDetailFetch({ metricsData: [] })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    // The strip waits for the series, then explains the empty state.
    await waitFor(() =>
      expect(screen.getByText('Volume · 24h').closest('[title]')).toHaveAttribute(
        'title',
        'No events in the last 24h',
      ))
    // The Events list's own sentence for the same state.
    expect(screen.getByText('Change vs prior 24h').closest('[title]')).toHaveAttribute(
      'title',
      'No metrics collected for this event in the last 48h.',
    )
  })

  it('offers the section switch, which writes the section to the URL', async () => {
    installEventDetailFetch({ metricsData: [] })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const nav = screen.getByRole('navigation', { name: 'Event sections' })
    expect(within(nav).getAllByRole('button').map(button => button.textContent)).toEqual([
      'Overview', 'Specification', 'Monitoring', 'History',
    ])
    expect(within(nav).getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'location')
    fireEvent.click(within(nav).getByRole('button', { name: 'Specification' }))
    expect(within(nav).getByRole('button', { name: 'Specification' })).toHaveAttribute('aria-current', 'location')
  })

  it('hands the section and URL to a chart tab opened after a Specification jump', async () => {
    installEventDetailFetch({ metricsData: [] })
    renderEventDetail('?section=spec')
    await screen.findByRole('heading', { name: 'checkout_completed' })
    const nav = screen.getByRole('navigation', { name: 'Event sections' })
    expect(within(nav).getByRole('button', { name: 'Specification' })).toHaveAttribute('aria-current', 'location')

    fireEvent.mouseDown(await screen.findByRole('tab', { name: /Distribution/i }), { button: 0 })
    fireEvent.click(screen.getByRole('tab', { name: /Distribution/i }))

    await waitFor(() =>
      expect(within(nav).getByRole('button', { name: 'Monitoring' })).toHaveAttribute('aria-current', 'location'))
    const params = new URLSearchParams(screen.getByTestId('location-search').textContent ?? '')
    expect(params.get('section')).toBe('monitoring')
    expect(params.get('tab')).toBe('distribution')
  })

  it('holds a deep-linked section while the late queries are still loading', async () => {
    anchorCalls.length = 0
    const fetchSpy = installEventDetailFetch({ metricsData: [] })
    const base = fetchSpy.getMockImplementation()!
    let releaseMetrics!: () => void
    const gate = new Promise<void>(resolve => { releaseMetrics = resolve })
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).includes('/events/event-1/metrics')) await gate
      return base(input, init)
    })
    renderEventDetail('?section=spec')
    await screen.findByRole('heading', { name: 'checkout_completed' })
    await waitFor(() => expect(anchorCalls.length).toBeGreaterThan(0))
    const isPending = anchorCalls[0]![1]?.isPending
    // The anchor is told the series is still on its way, so it outlives its quiet period.
    expect(isPending?.()).toBe(true)
    releaseMetrics()
    await waitFor(() => expect(isPending?.()).toBe(false))
  })

  it('pins the section switch under the top bar', async () => {
    installEventDetailFetch({ metricsData: [] })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })
    expect(screen.getByRole('navigation', { name: 'Event sections' }).className).toContain('sticky')
  })

  it('does not claim "no events" before the series arrives', async () => {
    const fetchSpy = installEventDetailFetch({ metricsData: [] })
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) => {
      if (String(input).includes('/events/event-1/metrics')) return new Promise<Response>(() => {})
      return base(input, init)
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.getByText('Volume · 24h').closest('[title]')).toBeNull()
    expect(screen.queryByTitle('No events in the last 24h')).toBeNull()
  })

  it('de-emphasises and explains empty drift and last-seen stats', async () => {
    // Visual de-emphasis (var(--fg-faint)) is verified by inspection; the testable
    // contract is the hover hint that explains the empty "0" / "—" values.
    installEventDetailFetch({
      event: { ...eventFixture(), drift_count: 0, last_seen_at: null },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.getByText('Schema drifts').closest('[title]')).toHaveAttribute(
      'title',
      'No schema drifts detected',
    )
    // "Last seen" also labels a Properties row, so pick the stat card (the only
    // "Last seen" wrapped in a title-bearing element).
    const lastSeenStat = screen
      .getAllByText('Last seen')
      .map(node => node.closest('[title]'))
      .find(Boolean)
    expect(lastSeenStat).toHaveAttribute('title', 'No hits recorded yet')
  })

  it('coaches empty volume metrics and empty change history instead of blank panels', async () => {
    // No metric points and (per installEventDetailFetch) no history entries, so
    // both lower panels should render their coached empty states.
    installEventDetailFetch({ metricsData: [] })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.getByText('No metrics data available')).toBeInTheDocument()
    expect(
      screen.getByText('Run a scan to start collecting volume metrics for this scope.'),
    ).toBeInTheDocument()

    expect(screen.getByText('No recent changes')).toBeInTheDocument()
    expect(
      screen.getByText("Edits to this event's definition will show up here."),
    ).toBeInTheDocument()
  })

  it('exposes table semantics for the Fields and Details tables', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.getByRole('table', { name: 'Fields' })).toBeInTheDocument()

    const properties = screen.getByRole('table', { name: 'Details' })
    expect(properties).toBeInTheDocument()
    expect(within(properties).getAllByRole('row').length).toBeGreaterThan(0)
    expect(within(properties).getAllByRole('rowheader')[0]).toHaveTextContent('Event type')
  })

  it('shows the scan identity only once a rename has parted it from the name', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })
    // The fixture's identity equals its name, so a row saying so would be noise.
    expect(screen.queryByText('Scan identity')).not.toBeInTheDocument()

    cleanup()
    installEventDetailFetch({
      event: {
        ...eventFixture(),
        name: 'Checkout completed',
        source_name: 'checkout_completed',
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'Checkout completed' })

    // Once they differ this row is the only place that says which event the
    // warehouse is still feeding.
    const properties = screen.getByRole('table', { name: 'Details' })
    expect(within(properties).getByText('Scan identity')).toBeInTheDocument()
    expect(within(properties).getByText('checkout_completed')).toBeInTheDocument()
  })

  it('tells the authoring date and the first traffic apart', async () => {
    installEventDetailFetch({
      event: { ...eventFixture(), first_seen_at: '2026-01-03T00:00:00Z' },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const properties = screen.getByRole('table', { name: 'Details' })
    const row = (label: string) =>
      within(properties).getByText(label).closest('[role="row"]') as HTMLElement
    expect(within(row('Created')).getByText(/2026/)).toHaveTextContent(/Jan 1|01/)
    expect(within(row('First seen in data')).getByText(/2026/)).toHaveTextContent(/Jan 3|03/)
    // No owner on the event and none on its type: the type's owners are asked
    // for first, so the row settles on "—" once they answer.
    expect(await within(row('Owner')).findByText('—')).toBeInTheDocument()
  })

  it('says an unseen event has not been seen, rather than naming its authoring date', async () => {
    installEventDetailFetch({ event: { ...eventFixture(), first_seen_at: null } })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const properties = screen.getByRole('table', { name: 'Details' })
    const firstSeen = within(properties)
      .getByText('First seen in data')
      .closest('[role="row"]') as HTMLElement
    expect(within(firstSeen).getByText('—')).toBeInTheDocument()
  })

  it('names the successor, and links to it, once one is set', async () => {
    installEventDetailFetch({
      event: { ...eventFixture(), superseded_by_event_id: 'event-2' },
      successor: { ...eventFixture(), id: 'event-2', name: 'checkout_finished' },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const properties = screen.getByRole('table', { name: 'Details' })
    const link = await within(properties).findByRole('link', { name: 'checkout_finished' })
    expect(link).toHaveAttribute('href', '/p/demo/monitoring/event/event-2')
  })

  it('falls back to the successor id when the successor cannot be read', async () => {
    // A link to a name we do not have is worse than the id: the id is at least
    // something the reader can look up.
    installEventDetailFetch({
      event: { ...eventFixture(), superseded_by_event_id: 'event-2' },
      successor: null,
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const properties = screen.getByRole('table', { name: 'Details' })
    expect(await within(properties).findByText('event-2')).toBeInTheDocument()
    expect(within(properties).queryByRole('link')).toBeNull()
  })

  it('says nothing about a replacement when none is named', async () => {
    installEventDetailFetch()
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.queryByText('Replaced by')).not.toBeInTheDocument()
  })

  it('shows an open sunset-overdue finding with its 24h volume (#258)', async () => {
    installEventDetailFetch({
      event: {
        ...eventFixture(),
        status: 'deprecated',
        sunset_at: '2026-01-01T00:00:00Z',
        lifecycle_findings: [
          {
            id: 'lf-1',
            event_id: 'event-1',
            kind: 'sunset_overdue',
            first_seen_at: '2026-01-02T00:00:00Z',
            last_seen_at: '2026-01-02T00:00:00Z',
            resolved_at: null,
            volume_24h: 1240,
            successor_volume_7d: null,
          },
          {
            // Resolved: the condition cleared, so it is history, not a warning.
            id: 'lf-2',
            event_id: 'event-1',
            kind: 'successor_silent',
            first_seen_at: '2026-01-01T00:00:00Z',
            last_seen_at: '2026-01-01T00:00:00Z',
            resolved_at: '2026-01-02T00:00:00Z',
            volume_24h: null,
            successor_volume_7d: 0,
          },
        ],
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const panel = await screen.findByRole('region', { name: 'Lifecycle' })
    expect(within(panel).getByText('Past its sunset date and still receiving data')).toBeInTheDocument()
    expect(within(panel).getByText(/1,240 events in the last 24h/)).toBeInTheDocument()
    expect(within(panel).queryByText('Its successor has gone silent')).toBeNull()
  })

  it('says a successor went silent from the deprecated side (#258)', async () => {
    installEventDetailFetch({
      event: {
        ...eventFixture(),
        status: 'deprecated',
        lifecycle_findings: [{
          id: 'lf-3',
          event_id: 'event-1',
          kind: 'successor_silent',
          first_seen_at: '2026-01-02T00:00:00Z',
          last_seen_at: '2026-01-02T00:00:00Z',
          resolved_at: null,
          successor_volume_7d: 0,
        }],
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const panel = await screen.findByRole('region', { name: 'Lifecycle' })
    expect(within(panel).getByText('Its successor has gone silent')).toBeInTheDocument()
    expect(within(panel).getByText(/0 events in the last 7 days/)).toBeInTheDocument()
  })

  it('says the successor itself is silent on the successor page, whatever its status (#258)', async () => {
    installEventDetailFetch({
      event: {
        ...eventFixture(),
        // Deprecated in turn: the wording must follow the finding's ids, not status.
        status: 'deprecated',
        lifecycle_findings: [{
          id: 'lf-4',
          event_id: 'event-0',
          kind: 'successor_silent',
          related_event_id: 'event-1',
          related_event_name: 'checkout_completed',
          first_seen_at: '2026-01-02T00:00:00Z',
          last_seen_at: '2026-01-02T00:00:00Z',
          resolved_at: null,
          successor_volume_7d: 0,
        }],
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const panel = await screen.findByRole('region', { name: 'Lifecycle' })
    expect(within(panel).getByText('Replaces a deprecated event but receives no data')).toBeInTheDocument()
    expect(within(panel).queryByText('Its successor has gone silent')).toBeNull()
  })

  it('says the successor went silent on the deprecated page even when its status was edited (#258)', async () => {
    installEventDetailFetch({
      event: {
        ...eventFixture(),
        status: 'live',
        lifecycle_findings: [{
          id: 'lf-5',
          event_id: 'event-1',
          kind: 'successor_silent',
          related_event_id: 'event-2',
          related_event_name: 'checkout_finished',
          first_seen_at: '2026-01-02T00:00:00Z',
          last_seen_at: '2026-01-02T00:00:00Z',
          resolved_at: null,
          successor_volume_7d: 0,
        }],
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const panel = await screen.findByRole('region', { name: 'Lifecycle' })
    expect(within(panel).getByText('Its successor has gone silent')).toBeInTheDocument()
  })

  it('shows migration progress on a deprecated event with a successor (#258)', async () => {
    installEventDetailFetch({
      event: { ...eventFixture(), status: 'deprecated', superseded_by_event_id: 'event-2' },
      successor: { ...eventFixture(), id: 'event-2', name: 'checkout_finished' },
      migration: {
        old: { event_id: 'event-1', name: 'checkout_completed', daily_avg_7d: 1240.4 },
        new: { event_id: 'event-2', name: 'checkout_finished', daily_avg_7d: 3800 },
        ratio: 3.06,
      },
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const progress = await screen.findByTestId('event-migration')
    expect(progress).toHaveTextContent('Old 1,240/day → New 3,800/day')
    expect(progress).toHaveTextContent('3.1× the old volume')
    expect(within(progress).getByRole('link', { name: 'checkout_finished' }))
      .toHaveAttribute('href', '/p/demo/monitoring/event/event-2')
  })

  it('credits a scan transition to its author label and a person to their email (#258)', async () => {
    installEventDetailFetch({
      history: [
        {
          id: 'ch-1',
          event_id: 'event-1',
          user_id: null,
          user_email: null,
          author_label: 'tripl (scan)',
          field: 'status',
          old_value: 'planned',
          new_value: 'live',
          created_at: '2026-01-02T00:00:00Z',
        },
        {
          id: 'ch-2',
          event_id: 'event-1',
          user_id: 'user-1',
          user_email: 'ana@example.com',
          author_label: null,
          field: 'description',
          old_value: null,
          new_value: 'Checkout done',
          created_at: '2026-01-01T00:00:00Z',
        },
      ],
    })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const authors = await screen.findAllByTestId('event-history-author')
    expect(authors.map(node => node.textContent)).toEqual([' · tripl (scan)', ' · ana@example.com'])
  })

  it('shows no lifecycle block for a live event with no findings', async () => {
    installEventDetailFetch({ event: { ...eventFixture(), lifecycle_findings: [] } })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    expect(screen.queryByRole('region', { name: 'Lifecycle' })).toBeNull()
    expect(screen.queryByTestId('event-migration')).toBeNull()
  })

  it('names an owner the roster cannot resolve as unknown, not as still loading', async () => {
    // The harness answers no `/users` request, so the roster query fails —
    // the same outcome as a member who has since been removed.
    installEventDetailFetch({ event: { ...eventFixture(), owner_id: 'u-ghost' } })
    renderEventDetail()
    await screen.findByRole('heading', { name: 'checkout_completed' })

    const properties = screen.getByRole('table', { name: 'Details' })
    const ownerRow = within(properties).getByText('Owner').closest('[role="row"]') as HTMLElement
    expect(await within(ownerRow).findByText('Unknown user')).toBeInTheDocument()
  })
})
