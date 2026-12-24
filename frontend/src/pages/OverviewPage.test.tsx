import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider } from '@/components/theme-provider'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { ActivityPanel } from '@/components/activity-panel'
import { ActiveProjectContext } from '@/components/active-project-context'
import { BranchContext } from '@/components/branch-context-internal'
import { setOnboardingDismissed } from '@/lib/onboardingDismissal'
import OverviewPage from './OverviewPage'
import { formatNumber } from '@/lib/format'
import type { Project } from '@/types'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'

type LatestScanJob = NonNullable<Project['summary']>['latest_scan_job']

function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

const PROJECT = {
  id: 'project-1',
  name: 'Demo',
  slug: 'demo',
  description: '',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  summary: {
    event_type_count: 6,
    event_count: 2483,
    active_event_count: 323,
    implemented_event_count: 320,
    review_pending_event_count: 8,
    archived_event_count: 12,
    variable_count: 40,
    scan_count: 5,
    // Superset, event-scope-inclusive count. The Overview must NOT use this for
    // "Significant signals" — it has to follow the (empty) signals array instead (H1).
    monitoring_signal_count: 5,
    latest_scan_job: null as LatestScanJob,
    latest_signal: null,
  },
}

/** An ISO bucket start `hoursAgo` hours before now. */
function hoursAgo(hours: number): string {
  return new Date(Date.now() - hours * 60 * 60 * 1000).toISOString()
}

interface MockOpts {
  /** Replaces the project summary (merged over PROJECT.summary). */
  summary?: Partial<typeof PROJECT.summary> & Record<string, unknown>
  activity?: unknown[]
  signals?: unknown[]
  incidents?: unknown[]
  sources?: unknown[]
  /** `GET /source-freshness` rows (F16, #269). */
  freshness?: unknown[]
  scanConfigName?: string | null
  /** `null` models a project with no scan config at all — the bare empty series. */
  scanConfigId?: string | null
  /** `[]` models a scan whose buckets all predate the card's 7-day window. */
  volumeData?: Array<{
    bucket: string
    count: number
    expected_count: number | null
    is_anomaly?: boolean
  }>
  kpiSeries?: number[]
  topEvents?: Array<{ event_id: string; name: string; total_count: number; window_total_count?: number }>
  /** Never settles the volume request, so the card stays in its pending state. */
  holdVolume?: boolean
  /** Fields merged over PROJECT on `GET /projects/demo` (a demo's fill state). */
  project?: Record<string, unknown>
  shadow?: { items: unknown[]; total: number; new_count: number }
  dead?: { items: unknown[]; total: number; days: number }
  /** The dead-events request answers 500. */
  deadFails?: boolean
  /** The data-sources request answers 500. */
  sourcesFail?: boolean
  signalsFail?: boolean
  /** The project request (and its summary) answers 500. */
  projectFail?: boolean
  drifts?: { items: unknown[]; total: number }
  ownedEvents?: Array<{ id: string; name: string }>
  watchedEvents?: Array<{ id: string; name: string }>
  watchedTypes?: unknown[]
  typeOwners?: unknown[]
  eventTypes?: Array<{ id: string; name: string }>
}

function mockFetch(opts?: MockOpts) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (url.includes('/metrics/total')) {
      if (opts?.holdVolume) return new Promise<Response>(() => {})
      return jsonResponse({
        scope: 'project_total',
        scan_config_id: opts?.scanConfigId === undefined ? 'scan-1' : opts.scanConfigId,
        // The card charts ONE scan config and names it.
        scan_config_name: opts?.scanConfigName ?? 'Snowplow Pageviews (iOS)',
        event_id: null,
        event_type_id: null,
        interval: 'hour',
        latest_signal: null,
        data: opts?.volumeData ?? [
          { bucket: hoursAgo(2), count: 10, expected_count: null },
          { bucket: hoursAgo(1), count: 25, expected_count: null },
        ],
        forecast: [],
      })
    }
    if (url.includes('/overview/kpi-series')) {
      const series = opts?.kpiSeries ?? [1, 2, 3]
      return jsonResponse({ days: series.length, new_events: series })
    }
    if (url.includes('/overview/top-events')) return jsonResponse(opts?.topEvents ?? [])
    // No branch for the metrics catalog, the event-type list or the per-id event
    // lookup: every signal carries its own `scope_name`, so those three requests
    // are gone and any survivor lands on the throw below.
    if (url.includes('/alert-inbox')) {
      const items = opts?.incidents ?? []
      return jsonResponse({ items, total: items.length, next_cursor: null, window_truncated_at: null })
    }
    if (url.includes('/anomalies/signals')) {
      if (opts?.signalsFail) return new Response('{"detail":"boom"}', { status: 500 })
      return jsonResponse(opts?.signals ?? [])
    }
    // Home's three buckets and its "Mine" block.
    if (url.includes('/reconciliation/shadow-events')) {
      return jsonResponse(opts?.shadow ?? { items: [], total: 0, new_count: 0 })
    }
    if (url.includes('/reconciliation/dead-events')) {
      if (opts?.deadFails) return new Response('{"detail":"boom"}', { status: 500 })
      return jsonResponse(opts?.dead ?? { items: [], total: 0, days: 30 })
    }
    if (url.includes('/property-drifts')) {
      return jsonResponse(opts?.drifts ?? { items: [], total: 0 })
    }
    if (url.includes('/projects/demo/events?')) {
      const mine = url.includes('owner=me') ? opts?.ownedEvents : opts?.watchedEvents
      return jsonResponse({ items: mine ?? [], total: mine?.length ?? 0 })
    }
    if (url.includes('/projects/demo/subscriptions')) return jsonResponse(opts?.watchedTypes ?? [])
    if (url.includes('/projects/demo/event-type-owners')) return jsonResponse(opts?.typeOwners ?? [])
    if (url.includes('/projects/demo/event-types')) return jsonResponse(opts?.eventTypes ?? [])
    if (url.includes('/activity/projects/')) return jsonResponse(opts?.activity ?? [])
    if (url.includes('/data-sources')) {
      if (opts?.sourcesFail) return new Response('{"detail":"boom"}', { status: 500 })
      return jsonResponse(opts?.sources ?? [])
    }
    if (url.includes('/source-freshness')) return jsonResponse(opts?.freshness ?? [])
    // The newcomer card's contacts and its Start here lookup.
    if (url.includes('/users')) {
      return jsonResponse([
        { id: 'user-owner', email: 'olga@example.com', name: 'Olga', role: 'owner', created_at: '2026-01-01T00:00:00Z' },
      ])
    }
    if (url.includes('/projects/demo/members')) return jsonResponse([])
    if (url.includes('/projects/demo/docs')) {
      return jsonResponse({
        project: { slug: 'demo', name: 'Demo' },
        organization: { id: 'o1', slug: 'default', name: 'Default' },
        project_docs: [],
        organization_docs: [],
        limits: { max_file_bytes: 1, max_files: 1 },
      })
    }
    // Plan health (F15, #268): a project with nothing scored yet.
    if (url.includes('/projects/demo/health')) {
      return jsonResponse({
        score: null,
        grade: null,
        scored_events: 0,
        healthy_count: 0,
        warning_count: 0,
        unhealthy_count: 0,
        component_averages: [],
        worst: [],
        trend: [],
        previous_score: null,
        computed_at: '2026-01-01T00:00:00Z',
      })
    }
    // A working branch asks for the project with its branch in the query.
    if (url.endsWith('/projects/demo') || url.includes('/projects/demo?')) {
      if (opts?.projectFail) return new Response('{"detail":"boom"}', { status: 500 })
      return jsonResponse({
        ...PROJECT,
        ...opts?.project,
        summary: { ...PROJECT.summary, ...opts?.summary },
      })
    }
    // The first-scan block's scan and its jobs: one hourly scan, one finished read.
    if (url.includes('/projects/demo/scans/scan-1/jobs')) {
      return jsonResponse([{ id: 'job-1', status: 'completed', result_summary: {} }])
    }
    if (url.endsWith('/projects/demo/scans')) {
      return jsonResponse([{ id: 'scan-1', name: 'Warehouse scan', time_column: 'event_time', interval: '1h' }])
    }
    const ambient = matchAmbientGet(input, ['auth-status', 'branch-reviews'], init)
    if (ambient) return ambient
    throw recordUnhandledFetch(url)
  })
}

// OverviewPage renders OnboardingChecklist, which reads the current user via
// useAuth(); provide an AuthContext so that hook doesn't throw. An owner user
// keeps the checklist's owner-only steps in their normal (non-gated) state.
const AUTH_VALUE: AuthContextValue = {
  user: {
    id: 'user-1',
    email: 'owner@example.com',
    name: 'Owner',
    role: 'owner',
    is_platform_admin: false,
    orgs: [],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
  status: 'authenticated',
  error: null,
  isLoggingOut: false,
  logout: async () => {},
  refresh: () => {},
}

// A member of the organization who did not set the project up.
const MEMBER_AUTH: AuthContextValue = {
  ...AUTH_VALUE,
  user: { ...AUTH_VALUE.user!, id: 'user-member', email: 'member@example.com', name: 'Member', role: 'member' },
}

function renderOverview(
  path = '/p/demo/overview',
  activeProject?: Project,
  auth: AuthContextValue = AUTH_VALUE,
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={auth}>
        <ThemeProvider>
          {/* The shell's project, as the Layout provides it. */}
          <ActiveProjectContext.Provider value={activeProject}>
            <MemoryRouter initialEntries={[path]}>
              <Routes>
                <Route path="/p/:slug/overview" element={<OverviewPage />} />
              </Routes>
            </MemoryRouter>
          </ActiveProjectContext.Provider>
        </ThemeProvider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('OverviewPage', () => {
  it('is headed Home, as the sidebar names it, with no eyebrow and never the project', async () => {
    mockFetch()
    const { container } = renderOverview()

    await screen.findByRole('heading', { level: 1, name: 'Home' })
    // A main page sits under no sidebar heading; the project is the top bar's.
    expect(container.querySelector('[data-slot="page-eyebrow"]')).toBeNull()
  })

  it('renders the KPI strip with active events and plan coverage', async () => {
    mockFetch()
    renderOverview()

    expect(await screen.findByRole('heading', { level: 1, name: 'Home' })).toBeInTheDocument()
    expect(screen.getByText('Active events')).toBeInTheDocument()

    // active_event_count = 323 → "323"
    expect(await screen.findByText('323')).toBeInTheDocument()
    // plan coverage 320/323 → "99.1%", identical to the projects dashboard
    expect(await screen.findByText('99.1%')).toBeInTheDocument()
    // Named as on the Coverage page the tile opens.
    expect(screen.getByText('Plan coverage')).toBeInTheDocument()
    // ...and the counts behind the percentage, printed with it.
    expect(screen.getByText('320 of 323 active events implemented')).toBeInTheDocument()
  })

  it('names the scan the volume card charts, not "project total"', async () => {
    // The card plots ONE scan. Labelled "Volume · project total" it read
    // as the project's whole volume while showing 2.4 % of it — with a "Top
    // events · 48h" row 12x larger directly beneath.
    mockFetch()
    renderOverview()

    expect(
      await screen.findByText('Volume · Snowplow Pageviews (iOS) · 7d'),
    ).toBeInTheDocument()
    expect(screen.queryByText('Volume · project total')).not.toBeInTheDocument()
    expect(
      screen.getByText('This scan only — Top events below counts every scan.'),
    ).toBeInTheDocument()
    // The headline is the last 24 hours (10 + 25), not the newest bucket.
    expect(await screen.findByText('35')).toBeInTheDocument()
    expect(screen.getByText('last 24h · chart covers 7d')).toBeInTheDocument()
  })

  it('says in the volume card that a demo is still filling in its history', async () => {
    // The card's 7 days open as two while the fill runs; the compact notice
    // says the rest is on its way, inside the card rather than at the top.
    const filling = { is_demo: true, demo_history_status: 'filling', demo_history_progress: 40 }
    mockFetch({ project: filling })
    renderOverview('/p/demo/overview', { ...PROJECT, ...filling } as unknown as Project)

    const volume = await screen.findByRole('region', { name: 'Volume · Snowplow Pageviews (iOS) · 7d' })
    await waitFor(() =>
      expect(volume.querySelector('[data-slot="demo-history-fill-notice"]')).toHaveTextContent(
        'History is still loading.',
      ),
    )
  })

  it('shows no fill notice outside a filling demo', async () => {
    mockFetch()
    renderOverview('/p/demo/overview', PROJECT as unknown as Project)

    await screen.findByRole('region', { name: 'Volume · Snowplow Pageviews (iOS) · 7d' })
    expect(document.querySelector('[data-slot="demo-history-fill-notice"]')).toBeNull()
  })

  it('heads the volume card with the last 24h against the day before, on a dated axis', async () => {
    // "6,556 · latest bucket · 167 buckets" was one partial hour and internal
    // vocabulary; the flagged bucket behind the Significant signals KPI was invisible.
    mockFetch({
      volumeData: [
        { bucket: hoursAgo(40), count: 100, expected_count: null },
        { bucket: hoursAgo(30), count: 100, expected_count: null },
        { bucket: hoursAgo(5), count: 150, expected_count: null, is_anomaly: true },
        { bucket: hoursAgo(1), count: 100, expected_count: null },
      ],
    })
    const { container } = renderOverview()

    expect(
      await screen.findByRole('group', {
        name: 'Volume in the last 24 hours: 250, +25% against the 24 hours before',
      }),
    ).toBeInTheDocument()
    // The change says what it compares, in words rather than a hover title.
    expect(screen.getByText('+25% vs prior 24h')).toBeInTheDocument()
    expect(screen.queryByText(/latest bucket/)).not.toBeInTheDocument()
    expect(screen.queryByText(/buckets$/)).not.toBeInTheDocument()
    // The axis ends at "now" at the series' cadence ("hour" is not a scan
    // interval code, so only "now" is printed for this fixture).
    expect(screen.getByText('now')).toBeInTheDocument()
    // The flagged bucket gets the sparkline's anomaly marker.
    expect(container.querySelector('circle[fill="var(--danger)"]')).not.toBeNull()
    // And the card opens the drilldown it summarises.
    expect(screen.getByRole('link', { name: 'Open chart' })).toHaveAttribute(
      'href',
      '/p/demo/monitoring/project-total/scan-1',
    )
  })

  it('bounds the volume request to a 7-day window', async () => {
    // The call passed no params at all, so the endpoint summed the scan's whole
    // metric history — and the panel was still fetching 2.2s after the KPI strip,
    // Top events, the Changed sharply bucket and Recent activity had all rendered.
    const fetchSpy = mockFetch()
    renderOverview()

    expect(await screen.findByText('Volume · Snowplow Pageviews (iOS) · 7d')).toBeInTheDocument()

    const totalUrl = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .find((url) => url.includes('/metrics/total'))
    expect(totalUrl).toBeDefined()
    const params = new URL(totalUrl!, 'http://localhost').searchParams
    const from = Date.parse(params.get('from') ?? '')
    const to = Date.parse(params.get('to') ?? '')
    expect(Number.isNaN(from)).toBe(false)
    expect(Number.isNaN(to)).toBe(false)
    expect(to - from).toBe(7 * 24 * 60 * 60 * 1000)
  })

  it('reserves the volume card with a skeleton while it loads', async () => {
    // On all three production projects the whole rest of the page was rendered
    // while this card read a bare "Loading…" in an empty box — pending, but
    // reading as broken, and growing a subtitle line when the series landed.
    mockFetch({ holdVolume: true, summary: { latest_scan_job: SCANNED_JOB } })
    renderOverview()

    // The rest of the page has settled...
    expect(await screen.findByText('Nothing changed sharply.')).toBeInTheDocument()
    expect(await screen.findByText('No recent activity.')).toBeInTheDocument()

    // ...while the volume card holds its shape instead of a bare string.
    const volumeCard = (await screen.findByText('Volume · 7d')).closest('section')
    expect(volumeCard).not.toBeNull()
    expect(
      (volumeCard as HTMLElement).querySelectorAll('[data-slot="skeleton"]').length,
    ).toBeGreaterThan(0)
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()
    // ...and never claims emptiness before the answer arrives.
    expect(screen.queryByText('No volume data yet.')).not.toBeInTheDocument()
    // The skeleton blocks are aria-hidden, so the pending state is still spoken.
    expect(screen.getByText('Loading volume…')).toBeInTheDocument()
    // The header keeps its second line rather than growing one on arrival.
    expect(
      screen.getByText('This scan only — Top events below counts every scan.'),
    ).toBeInTheDocument()
  })

  it('falls back to an unnamed volume title when no scan is resolved', async () => {
    mockFetch({ scanConfigName: null })
    renderOverview()

    expect(await screen.findByText('Volume · 7d')).toBeInTheDocument()
    expect(screen.queryByText('Volume · project total')).not.toBeInTheDocument()
  })

  it('names the window on the volume card, and blames the window when it is empty', async () => {
    // The card is capped at 7 days but said so nowhere, so a scan that stopped
    // more than a week ago — the state the failing-scan chip exists to surface —
    // rendered "No volume data yet." over a project with months of buckets.
    mockFetch({ volumeData: [] })
    renderOverview()

    expect(await screen.findByText(/No volume in the last 7 days\./)).toBeInTheDocument()
    expect(screen.queryByText('No volume data yet.')).not.toBeInTheDocument()
    // The drilldown carries a range selector, so it can show what the window hides.
    expect(screen.getByRole('link', { name: /See this scan’s full history/ })).toHaveAttribute(
      'href',
      '/p/demo/monitoring/project-total/scan-1',
    )
  })

  it('still says "yet" when the project has no scan config at all', async () => {
    // The one case where nothing has ever been collected: the endpoint returns a
    // bare empty series with no scan id, so no window can be blamed.
    mockFetch({ volumeData: [], scanConfigId: null, scanConfigName: null })
    renderOverview()

    expect(await screen.findByText('No volume data yet.')).toBeInTheDocument()
    expect(screen.queryByText(/No volume in the last 7 days/)).not.toBeInTheDocument()
  })

  it('says the top-events panel spans every scan', async () => {
    // Top events sums ALL scans while the volume card above charts one, so an
    // event's 48h count can exceed the card's total. Saying so is what keeps
    // the two panels from reading as a contradiction.
    mockFetch()
    renderOverview()

    expect(
      await screen.findByText('Across every scan in this project.'),
    ).toBeInTheDocument()
  })

  it('gives top-event labels room to stay distinct', async () => {
    // The three biggest events on acme-ios share a 21-character prefix, so a
    // fixed 10rem label column truncated all three to the identical string
    // "feature_flag:flag_use…" and the ranking became unreadable.
    const topEvents = [
      { event_id: 'e1', name: 'feature_flag:flag_use:app', total_count: 26514863 },
      { event_id: 'e2', name: 'feature_flag:flag_use:growthbook', total_count: 24077526 },
      { event_id: 'e3', name: 'feature_flag:flag_use:server', total_count: 2788812 },
    ]
    mockFetch({ topEvents })
    renderOverview()

    // Past the split length the name is a sr-only full text inside the sized wrapper.
    const label = (await screen.findByText('feature_flag:flag_use:growthbook')).closest(
      '[title]',
    ) as HTMLElement
    // The column tracks the panel width instead of being pinned at w-40, so a
    // wide panel shows the whole name — capped narrower than before so the bar
    // no longer starts mid-card, and full width (name above bar) on a phone.
    expect(label.className).not.toMatch(/\bw-40\b/)
    expect(label.className).toContain('sm:w-[min(40%,16rem)]')
    expect(label.className).not.toContain('mono')
    // Every row opens the event's monitoring page.
    expect(label.closest('a')).toHaveAttribute('href', '/p/demo/monitoring/event/e2')

    // Every name still renders in full in the DOM (and in the row's a11y name),
    // so nothing depends on hovering to tell the bars apart.
    for (const e of topEvents) {
      expect(
        screen.getByRole('listitem', { name: `${e.name}: ${formatNumber(e.total_count)} events` }),
      ).toBeInTheDocument()
    }
  })

  it("shows each top event's share of the project's volume", async () => {
    mockFetch({
      topEvents: [
        { event_id: 'e1', name: 'app_open', total_count: 600, window_total_count: 1000 },
        { event_id: 'e2', name: 'tap', total_count: 50, window_total_count: 1000 },
      ],
    })
    renderOverview()

    expect(await screen.findByRole('listitem', { name: 'app_open: 600 events, 60% of the total' })).toHaveTextContent('60%')
    expect(screen.getByRole('listitem', { name: 'tap: 50 events, 5% of the total' })).toBeInTheDocument()
  })

  it('captions the KPI sparkline as new events, not active events', async () => {
    // The series is COUNT(Event) grouped by created_at. Captioned "Active trend"
    // beside "ACTIVE EVENTS 2,413" it announced days of 4,618 — more active
    // events in one day than the project has in total — and the sr-only text
    // stated that falsehood outright.
    mockFetch({ kpiSeries: [1, 2, 3, 4] })
    renderOverview()

    expect(await screen.findByText('New events · 14d')).toBeInTheDocument()
    expect(screen.queryByText('Active trend · 14d')).not.toBeInTheDocument()
    expect(screen.getByText(/New events added by day: 1, 2, 3, 4\./)).toBeInTheDocument()
    expect(screen.queryByText(/Active events by day/)).not.toBeInTheDocument()
    expect(
      screen.getByRole('img', { name: /^New events added per day over the last 14 days\./ }),
    ).toBeInTheDocument()
  })

  it('keeps the open-signals headline in agreement with the signals panel', async () => {
    // monitoring_signal_count is 5, but the canonical signals array is empty.
    mockFetch({ summary: { latest_scan_job: SCANNED_JOB } })
    renderOverview()

    expect(await screen.findByText('Significant signals')).toBeInTheDocument()
    // The panel renders no rows...
    expect(await screen.findByText('Nothing changed sharply.')).toBeInTheDocument()
    // ...so the headline must read 0 — never the superset monitoring_signal_count (5).
    // Widgets now wait for the project query to confirm the slug exists (the .9
    // 404 short-circuit), so the signals stat resolves a tick after the panel —
    // await it rather than reading synchronously.
    const tile = await screen.findByRole('link', { name: /Significant signals/ })
    await waitFor(() => expect(tile).toHaveTextContent(/Significant signals.*0$/))
    expect(screen.queryByText('5')).not.toBeInTheDocument()
  })

  it('renders a friendly message for failed-scan activity, hiding raw internals', async () => {
    const rawError =
      "HTTPSConnectionPool(host='clickhouse.internal', port=8443): Read timed out. (read timeout=30)"
    mockFetch({
      activity: [
        {
          id: 'a1',
          project_id: 'project-1',
          project_slug: 'demo',
          project_name: 'Demo',
          type: 'scan',
          severity: 'high',
          action: 'failed',
          subject: 'Nightly metrics',
          next_step: 'Fix scan',
          title: 'Scan failed: Nightly metrics',
          detail: rawError,
          occurred_at: '2026-06-25T10:00:00Z',
          target_path: null,
        },
      ],
    })
    renderOverview()

    expect(
      await screen.findByText('Scan failed: the data source did not respond in time.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/HTTPSConnectionPool/)).not.toBeInTheDocument()
    expect(screen.queryByText(/clickhouse\.internal/)).not.toBeInTheDocument()
    // The activity title carries its full text as a native tooltip so a long
    // event reference stays readable when the row ellipsizes.
    expect(screen.getByText('Scan failed: Nightly metrics')).toHaveAttribute(
      'title',
      'Scan failed: Nightly metrics',
    )
  })

  // The card renders the activity rail's rows: a scan-generated event reads by
  // its values, as in the rail, not by its raw key=value signature.
  it('names a scan-generated event in Recent activity as the rail does', async () => {
    mockFetch({
      activity: [
        {
          id: 'event:e1',
          project_id: 'project-1',
          project_slug: 'demo',
          project_name: 'Demo',
          type: 'event',
          severity: 'low',
          action: 'added',
          subject: 'event_name=Home Screen View | screen_name=Home',
          next_step: null,
          title: 'Event created: event_name=Home Screen View | screen_name=Home',
          detail: 'screen_view',
          occurred_at: '2026-06-25T10:00:00Z',
          target_path: '/p/demo/events/e1',
        },
      ],
    })
    renderOverview()

    const row = await screen.findByRole('link', { name: /Event created: Home Screen View · Home/ })
    expect(row).toHaveAttribute('href', '/p/demo/events/e1')
    expect(screen.queryByText(/event_name=/)).not.toBeInTheDocument()
  })

  it('short-circuits to the full-page not-found on a project 404', async () => {
    // A nonexistent slug 404s the project query; the whole widget grid is
    // replaced by NotFoundPage and the project-scoped widgets never fire.
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/data-sources')) return jsonResponse([])
      if (url.includes('/projects/does-not-exist')) {
        return new Response(JSON.stringify({ detail: 'Project not found' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      const ambient = matchAmbientGet(input, ['auth-status', 'branch-reviews'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderOverview('/p/does-not-exist/overview')

    expect(await screen.findByText('Page not found')).toBeInTheDocument()
    // The KPI strip / widgets must not render alongside the not-found page.
    expect(screen.queryByRole('heading', { level: 1, name: 'Home' })).not.toBeInTheDocument()
  })

  it('labels a metric-scope signal with the name the server resolved', async () => {
    mockFetch({
      signals: [
        {
          scan_config_id: 'scan-1',
          scope_type: 'metric',
          scope_ref: 'metric-abc',
          scope_name: 'Checkout conversion',
          state: 'latest_scan',
          event_id: null,
          event_type_id: null,
          bucket: '2026-07-01T00:00:00Z',
          actual_count: 40,
          expected_count: 100,
          stddev: 5,
          z_score: -6,
          direction: 'drop',
        },
      ],
    })
    renderOverview()

    // "Metric · <display name>" — never the raw "Event <uuid8>" the old copy
    // produced for every scope it did not handle.
    expect(await screen.findByText('Drop on Metric · Checkout conversion')).toBeInTheDocument()
    expect(screen.queryByText(/Event metric-a/)).not.toBeInTheDocument()
  })

  it('labels event- and event-type-scope signals with their names, not a raw UUID', async () => {
    mockFetch({
      signals: [
        {
          scan_config_id: 'scan-1',
          scope_type: 'event',
          scope_ref: 'd78ddc27-4b1e-4a0c-9f77-2c9f0f2a51bd',
          scope_name: 'map:open:spot',
          state: 'latest_scan',
          event_id: 'd78ddc27-4b1e-4a0c-9f77-2c9f0f2a51bd',
          event_type_id: null,
          bucket: '2026-07-01T00:00:00Z',
          actual_count: 300,
          expected_count: 100,
          stddev: 12,
          z_score: 8,
          direction: 'spike',
        },
        {
          scan_config_id: 'scan-1',
          scope_type: 'event_type',
          scope_ref: '5f2b91aa-0d13-4c7e-9a26-1d8e3b7f42c1',
          scope_name: 'Map',
          state: 'latest_scan',
          event_id: null,
          event_type_id: '5f2b91aa-0d13-4c7e-9a26-1d8e3b7f42c1',
          bucket: '2026-07-01T00:00:00Z',
          actual_count: 20,
          expected_count: 100,
          stddev: 9,
          z_score: -7,
          direction: 'drop',
        },
      ],
    })
    renderOverview()

    // The bug: Overview rendered "Spike on Event d78ddc27" while the Anomalies
    // page showed the real name for the very same signal.
    expect(await screen.findByText('Spike on Event · map:open:spot')).toBeInTheDocument()
    expect(screen.queryByText(/Event d78ddc27/)).not.toBeInTheDocument()
    expect(await screen.findByText('Drop on Event type · Map')).toBeInTheDocument()
    expect(screen.queryByText(/Event type 5f2b91aa/)).not.toBeInTheDocument()
  })

  it('asks for no name catalog at all, because the names ride on the signals', async () => {
    // The panel fired one GET per rendered event id, plus the event-type list and
    // the metrics catalog, and showed uuid stubs on the default landing route
    // until they landed. It had already dropped a GET /events?limit=10000 (2,413
    // rows / 2.7 MB / ~3 s) for the per-id fan-out; this removes
    // the fan-out too.
    const fetchSpy = mockFetch({
      signals: [makeEventSignal('d78ddc27-4b1e-4a0c-9f77-2c9f0f2a51bd')],
    })
    renderOverview()

    expect(await screen.findByText('Spike on Event · map:open:spot')).toBeInTheDocument()
    const nameCalls = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .filter((url) => /\/events(\/|\?|$)|\/event-types|\/metrics(\?|$)/.test(url))
      // The "Mine" block's two short lists of what the reader owns and
      // watches are not a name lookup for the signals.
      .filter((url) => !/[?&](owner=me|watched=true)(&|$)/.test(url))
    expect(nameCalls).toEqual([])
  })

  it('says an unnameable scope is gone instead of printing its ref', async () => {
    // scope_name null is terminal — the event was deleted out from under the
    // row, the FKs being ondelete=SET NULL — so the row says so in words and the
    // ref stays in the tooltip, where it cannot be misread as a name.
    mockFetch({
      signals: [
        {
          scan_config_id: 'scan-1',
          scope_type: 'event',
          scope_ref: 'd78ddc27-4b1e-4a0c-9f77-2c9f0f2a51bd',
          scope_name: null,
          state: 'latest_scan',
          event_id: 'd78ddc27-4b1e-4a0c-9f77-2c9f0f2a51bd',
          event_type_id: null,
          bucket: '2026-07-01T00:00:00Z',
          actual_count: 300,
          expected_count: 100,
          stddev: 12,
          z_score: 8,
          direction: 'spike',
        },
      ],
    })
    renderOverview()

    const row = await screen.findByText('Spike on deleted event')
    expect(row).toHaveAttribute('title', 'Spike on Event d78ddc27')
    expect(screen.queryByText(/d78ddc27/)).not.toBeInTheDocument()
  })

  it('keeps a sub-unit baseline instead of rounding it away', async () => {
    // A `%` catalog metric stores a fraction (0.08 == 8%) and `metric` is a
    // first-class scope here, so Math.round put "1.2 vs 0" on the row while the
    // severity beside it was computed from 0.4.
    mockFetch({
      signals: [
        {
          scan_config_id: 'scan-1',
          scope_type: 'metric',
          scope_ref: 'metric-abc',
          scope_name: 'Checkout conversion',
          state: 'latest_scan',
          event_id: null,
          event_type_id: null,
          bucket: '2026-07-01T00:00:00Z',
          actual_count: 1.2,
          expected_count: 0.4,
          stddev: 0.1,
          z_score: 6,
          direction: 'spike',
        },
      ],
    })
    renderOverview()

    expect(await screen.findByText('1.2 vs 0.4 expected')).toBeInTheDocument()
  })

  it('labels a drop-to-zero signal as "dropped to zero", not the clamped z-score', async () => {
    mockFetch({
      signals: [
        {
          scan_config_id: 'scan-1',
          scope_type: 'metric',
          scope_ref: 'metric-abc',
          scope_name: 'Checkout conversion',
          state: 'latest_scan',
          event_id: null,
          event_type_id: null,
          bucket: '2026-07-01T00:00:00Z',
          actual_count: 0,
          expected_count: 80,
          stddev: 5,
          z_score: -20,
          direction: 'drop',
        },
      ],
    })
    renderOverview()

    const row = (await screen.findByText('Drop on Metric · Checkout conversion')).closest('a')
    expect(row).not.toBeNull()
    expect(row).toHaveTextContent('dropped to zero')
    // The repeated, clamped "z=-20.0" must not be surfaced for zeroed drops.
    expect(row).not.toHaveTextContent('z=-20')
  })

  it('scopes the source-health rail to this project plus global sources', async () => {
    mockFetch({
      sources: [
        makeSource({ id: 's-global', name: 'Shared warehouse', project_id: null }),
        makeSource({ id: 's-mine', name: 'Demo synthetic', project_id: 'project-1' }),
        makeSource({ id: 's-other', name: 'Other project source', project_id: 'project-2' }),
      ],
    })
    renderOverview()

    const health = await screen.findByRole('region', { name: 'Source health' })
    expect(await within(health).findByText('Shared warehouse')).toBeInTheDocument()
    expect(within(health).getByText('Demo synthetic')).toBeInTheDocument()
    // A source owned by a different project must not leak into this rail.
    expect(within(health).queryByText('Other project source')).not.toBeInTheDocument()
  })

  it('names the engine beside a source only when the name does not already say it', async () => {
    mockFetch({
      sources: [
        makeSource({ id: 's-a', name: 'ClickHouse', project_id: 'project-1' }),
        makeSource({ id: 's-b', name: 'Warehouse EU', project_id: 'project-1' }),
      ],
    })
    renderOverview()

    const health = await screen.findByRole('region', { name: 'Source health' })
    await within(health).findByText('Warehouse EU')
    // The title of the first row and the engine beside the second, not a third.
    expect(within(health).getAllByText('ClickHouse')).toHaveLength(2)
  })
})

describe('OverviewPage — active signals panel', () => {
  it('links to the full Anomalies list, with the count, from the capped panel', async () => {
    mockFetch({
      signals: Array.from({ length: 8 }, (_, index) => ({
        ...makeEventSignal(`event-${index}`),
        scope_name: `event_${index}`,
      })),
    })
    renderOverview()

    const changed = await screen.findByRole('region', { name: 'Changed sharply' })
    expect(await within(changed).findByRole('heading')).toHaveTextContent('Changed sharply8')
    expect(within(changed).getByRole('link', { name: /^View all/ })).toHaveAttribute(
      'href',
      '/p/demo/anomalies',
    )
  })

  it('renders both signals when two scans flag the same event on the same bucket', async () => {
    mockFetch({
      signals: [
        { ...makeEventSignal('ev-1'), scan_config_id: 'scan-legacy' },
        { ...makeEventSignal('ev-1'), scan_config_id: 'scan-live' },
      ],
    })
    renderOverview()

    // A duplicate key is a React console.error, which the test setup fails on.
    expect(await screen.findAllByText('Spike on Event · map:open:spot')).toHaveLength(2)
  })

  it('formats a metric signal in its unit when the server sends one', async () => {
    mockFetch({
      signals: [
        {
          ...makeEventSignal('metric-abc'),
          scope_type: 'metric',
          scope_ref: 'metric-abc',
          scope_name: 'Checkout conversion',
          event_id: null,
          actual_count: 0.043,
          expected_count: 0.12,
          relative_effect: 0.64,
          direction: 'drop',
          unit: '%',
        },
      ],
    })
    renderOverview()

    const row = await screen.findByRole('link', { name: /Drop on Metric · Checkout conversion/ })
    expect(row).toHaveTextContent('4.3% vs 12%')
  })
})

describe('OverviewPage — beside the activity rail', () => {
  function renderWithRail({ inline = true }: { inline?: boolean } = {}) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={AUTH_VALUE}>
          <ThemeProvider>
            <MemoryRouter initialEntries={['/p/demo/overview']}>
              <Routes>
                <Route
                  path="/p/:slug/overview"
                  element={
                    <>
                      <OverviewPage />
                      {/* Layout marks the rail it renders in flow as inline. */}
                      <ActivityPanel open slug="demo" inline={inline} />
                    </>
                  }
                />
              </Routes>
            </MemoryRouter>
          </ThemeProvider>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
  }

  it('drops its own Recent activity panel while the rail shows the same feed inline', async () => {
    mockFetch()
    renderWithRail()

    const rail = await screen.findByRole('complementary', { name: 'Activity feed' })
    // The rail is "Activity"; "Recent activity" is only Overview's card.
    expect(within(rail).getByText('Activity')).toBeInTheDocument()
    await screen.findByRole('heading', { level: 1, name: 'Home' })
    // The feed is in the rail, and not a second time in the page body.
    expect(screen.queryByText('Recent activity')).not.toBeInTheDocument()
  })

  it('keeps its panel behind the drawer, which covers the page rather than sitting beside it', async () => {
    mockFetch()
    renderWithRail({ inline: false })

    await screen.findByRole('heading', { level: 1, name: 'Home' })
    // The page keeps its own card (the drawer's title is "Activity").
    await waitFor(() => expect(screen.getAllByText('Recent activity')).toHaveLength(1))
  })

  it('keeps the panel when the rail is closed', async () => {
    mockFetch()
    renderOverview()

    expect(await screen.findByText('Recent activity')).toBeInTheDocument()
  })
})

function makeEventSignal(scopeRef: string) {
  return {
    scan_config_id: 'scan-1',
    scope_type: 'event',
    scope_ref: scopeRef,
    scope_name: 'map:open:spot',
    state: 'latest_scan',
    event_id: scopeRef,
    event_type_id: null,
    bucket: '2026-07-01T00:00:00Z',
    actual_count: 300,
    expected_count: 100,
    stddev: 12,
    z_score: 8,
    direction: 'spike',
  }
}

function makeSource(overrides: {
  id: string
  name: string
  project_id: string | null
  last_test_status?: string
  last_test_at?: string
  last_successful_scan_at?: string | null
}) {
  return {
    db_type: 'clickhouse',
    is_synthetic: false,
    host: 'h',
    port: 8123,
    database_name: 'db',
    username: 'u',
    password_set: false,
    timeout_seconds: null,
    json_path_discovery: null,
    connection_settings: {
      location: null,
      maximum_bytes_billed: null,
      dataset_allowlist: null,
      sslmode: null,
      sslrootcert: null,
      sslcert: null,
      search_path: null,
      sslkey_set: false,
    },
    last_test_at: '2026-07-01T00:00:00Z',
    last_test_status: 'success',
    last_test_message: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

describe('OverviewPage — design review follow-ups', () => {
  it('links the KPI tiles where the work is, under one review name', async () => {
    mockFetch()
    renderOverview()

    // "In review", the status name used everywhere, not "Needs review".
    const review = await screen.findByRole('link', { name: /^In review/ })
    expect(review).toHaveAttribute('href', '/p/demo/events/review')
    expect(screen.queryByText('Needs review')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /^Significant signals/ })).toHaveAttribute(
      'href',
      '/p/demo/anomalies',
    )
    expect(screen.getByRole('link', { name: /^Plan coverage/ })).toHaveAttribute(
      'href',
      '/p/demo/coverage',
    )
  })

  it('lists the first things to do under "Start here", most urgent first', async () => {
    mockFetch({
      summary: {
        open_incident_count: 4,
        failing_scan_config_count: 1,
        review_pending_event_count: 9,
      },
    })
    renderOverview()

    await screen.findByText('Start here')
    const names = [/Fix 1 failing scan/, /Triage 4 open incidents/, /Review 9 events/]
    const links = await Promise.all(names.map((name) => screen.findByRole('link', { name })))
    links.slice(1).forEach((link, i) => {
      expect(links[i]!.compareDocumentPosition(link) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })
    expect(links[0]).toHaveAttribute('href', '/p/demo/scans')
  })

  it('points the incident action at one chosen incident and keeps a link to the queue', async () => {
    const incident = (id: string, name: string, expected: number, actual: number) => ({
      correlation_group_id: id,
      direction: 'drop',
      actual_count: actual,
      expected_count: expected,
      latest_delivery_at: new Date().toISOString(),
      scope_names: [name],
      scope_ref: name,
    })
    mockFetch({
      summary: { open_incident_count: 2 },
      incidents: [incident('g-small', 'small_event', 20, 0), incident('g-big', 'big_event', 9000, 0)],
    })
    renderOverview()

    const link = await screen.findByRole('link', { name: /Look into big_event: dropped to zero/ })
    expect(link).toHaveAttribute('href', '/p/demo/alerting?incident=g-big')
    expect(screen.getByRole('link', { name: 'All 2 open incidents' })).toHaveAttribute(
      'href',
      '/p/demo/alerting',
    )
  })

  it('keeps the KPI figures neutral unless they are an exception', async () => {
    mockFetch()
    renderOverview()

    await screen.findByText('323')
    // "Implemented" used to be green whatever the ratio, and a zero signal
    // count green too — praise for nothing.
    const implemented = screen.getByText('Implemented').closest('dl') as HTMLElement
    expect(within(implemented).getByText('320')).not.toHaveAttribute('data-tone')
    const signals = screen.getByText('Significant signals').closest('dl') as HTMLElement
    expect(await within(signals).findByText('0')).not.toHaveAttribute('data-tone')
  })

  it('leaves out of the status line what Start here already lists', async () => {
    mockFetch({
      signals: [makeEventSignal('ev-1')],
      summary: {
        open_incident_count: 2,
        failing_scan_config_count: 1,
        failing_alert_destination_count: 1,
      },
    })
    renderOverview()

    // Start here carries the failing scan and the incidents, so the line under
    // the title does not repeat them.
    expect(await screen.findByRole('link', { name: /Fix 1 failing scan/ })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '2 open incidents from alert rules' })).toBeNull()
    expect(screen.queryByRole('link', { name: '1 failing scan' })).toBeNull()
    // A broken channel has no Start here action while scans fail (one delivery
    // action at a time), so it stays, linking to Alerting.
    expect(screen.getByRole('link', { name: '1 broken destination' })).toHaveAttribute(
      'href',
      '/p/demo/alerting',
    )
  })

  it('keeps every clause in the status line while Start here is hidden', async () => {
    // Start here waits on the data-sources request; with it failed, nothing
    // lists the actions, so the line says them.
    mockFetch({
      sourcesFail: true,
      signals: [makeEventSignal('ev-1')],
      summary: {
        open_incident_count: 2,
        failing_scan_config_count: 1,
        failing_alert_destination_count: 1,
      },
    })
    renderOverview()

    expect(await screen.findByRole('link', { name: '2 open incidents from alert rules' })).toHaveAttribute(
      'href',
      '/p/demo/alerting',
    )
    expect(screen.queryByText('Start here')).toBeNull()
    expect(screen.getByRole('link', { name: '1 failing scan' })).toHaveAttribute(
      'href',
      '/p/demo/scans',
    )
    expect(screen.getByRole('link', { name: '1 broken destination' })).toHaveAttribute(
      'href',
      '/p/demo/alerting',
    )
  })

  it('shows a signal as a % change with the z-score on hover, and does not pulse it', async () => {
    // 300 vs 100 expected: +200%.
    mockFetch({ signals: [makeEventSignal('ev-1')] })
    const { container } = renderOverview()

    const row = await screen.findByRole('link', { name: /Spike on Event · map:open:spot/ })
    const change = within(row).getByText('+200%')
    expect(change).toHaveAttribute('title', 'Major · z=8.0')
    expect(row).not.toHaveTextContent('z=8.0')
    expect(row.querySelector('.pulse-dot')).toBeNull()
    // The Significant signals KPI keeps its pulse; the list rows do not.
    expect(
      container.querySelectorAll('[data-slot="mini-stat-strip"] .pulse-dot'),
    ).toHaveLength(1)
    // Its word for screen readers is the signal's own, "open", not the
    // "active" of the events tile beside it.
    const kpi = screen.getByText('Significant signals').closest('dl') as HTMLElement
    expect(within(kpi).getByText('open')).toHaveClass('sr-only')
    expect(kpi).not.toHaveTextContent(/active/)
  })

  it('shows one empty state instead of five empty panels in a blank project', async () => {
    mockFetch({
      summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
      sources: [],
    })
    renderOverview()

    expect(
      await screen.findByRole('heading', { name: 'Home fills in after your first scan' }),
    ).toBeInTheDocument()
    // One way to connect a source: the getting-started checklist's first step.
    // The empty state under it says why the page is empty without a second
    // "Connect a data source" button.
    const steps = screen.getByRole('list', { name: 'Setup steps' })
    expect(within(steps).getByRole('link', { name: /Connect a data source/ })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Connect a data source' })).not.toBeInTheDocument()
    expect(screen.queryByText('Top events · 48h')).not.toBeInTheDocument()
    expect(screen.queryByText('Source health')).not.toBeInTheDocument()
    expect(screen.queryByText('What disagrees')).not.toBeInTheDocument()
    expect(screen.queryByText('Mine')).not.toBeInTheDocument()
  })

  it('gives a viewer the newcomer card instead of the setup checklist', async () => {
    mockFetch({
      summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
      sources: [],
      project: { my_role: 'viewer', can_mutate: false },
    })
    renderOverview('/p/demo/overview', undefined, MEMBER_AUTH)

    expect(await screen.findByRole('heading', { name: 'You are a viewer in Demo' })).toBeInTheDocument()
    expect(await screen.findByText('Owners: Olga.')).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Setup steps' })).not.toBeInTheDocument()
  })

  it('gives an editor who did not set the project up the newcomer card', async () => {
    mockFetch({
      summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
      sources: [],
      project: { my_role: 'editor', can_mutate: true, created_by_user_id: 'someone-else' },
    })
    renderOverview('/p/demo/overview', undefined, MEMBER_AUTH)

    expect(await screen.findByRole('heading', { name: 'You are an editor in Demo' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Setup steps' })).not.toBeInTheDocument()
  })

  it('keeps the setup checklist for the editor who created the project', async () => {
    mockFetch({
      summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
      sources: [],
      project: { my_role: 'editor', can_mutate: true, created_by_user_id: 'user-member' },
    })
    renderOverview('/p/demo/overview', undefined, MEMBER_AUTH)

    expect(await screen.findByRole('list', { name: 'Setup steps' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /You are an editor/ })).not.toBeInTheDocument()
  })

  it('shows an owner the checklist and no newcomer card', async () => {
    mockFetch({
      summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
      sources: [],
      project: { my_role: 'owner', can_mutate: true },
    })
    renderOverview()

    expect(await screen.findByRole('list', { name: 'Setup steps' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /^You are an? / })).not.toBeInTheDocument()
    expect(screen.queryByText('Start with six words')).not.toBeInTheDocument()
  })

  it('offers the empty state its own Connect button once the checklist is dismissed', async () => {
    setOnboardingDismissed('demo', 'project-1', true)
    try {
      mockFetch({
        summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
        sources: [],
      })
      renderOverview()

      // Owners can act on it straight away.
      expect(await screen.findByRole('link', { name: 'Connect a data source' })).toHaveAttribute(
        'href',
        '/settings/data-sources',
      )
      expect(screen.queryByRole('list', { name: 'Setup steps' })).not.toBeInTheDocument()
    } finally {
      // Unmount first: the reset notifies every mounted reader of the flag,
      // and a re-render after the test is an update outside act().
      cleanup()
      setOnboardingDismissed('demo', 'project-1', false)
    }
  })

  it('offers the Connect button the moment the checklist is dismissed on the page', async () => {
    try {
      mockFetch({
        summary: { active_event_count: 0, implemented_event_count: 0, review_pending_event_count: 0 },
        sources: [],
      })
      renderOverview()

      await screen.findByRole('list', { name: 'Setup steps' })
      expect(screen.queryByRole('link', { name: 'Connect a data source' })).not.toBeInTheDocument()

      // Nothing else re-renders the page here: the button has to follow the
      // dismissal itself, not wait for the next refetch.
      fireEvent.click(screen.getByRole('button', { name: 'Dismiss getting-started checklist' }))
      expect(await screen.findByRole('link', { name: 'Connect a data source' })).toHaveAttribute(
        'href',
        '/settings/data-sources',
      )
    } finally {
      // Unmount first: the reset notifies every mounted reader of the flag,
      // and a re-render after the test is an update outside act().
      cleanup()
      setOnboardingDismissed('demo', 'project-1', false)
    }
  })

  it('names a synthetic source once, with its status as a chip, and links the row', async () => {
    mockFetch({
      sources: [
        makeSource({ id: 's-demo', name: 'Demo warehouse', project_id: null }),
        {
          ...makeSource({ id: 's-syn', name: 'Synthetic warehouse', project_id: null }),
          db_type: 'synthetic',
          is_synthetic: true,
        },
      ],
    })
    renderOverview()

    const health = await screen.findByRole('region', { name: 'Source health' })
    const synthetic = (await within(health).findByText('Synthetic warehouse')).closest('a') as HTMLElement
    expect(synthetic).toHaveAttribute('href', '/settings/data-sources/s-syn')
    // The badge says "Synthetic"; the engine name no longer repeats it.
    expect(within(synthetic).queryByText('synthetic')).not.toBeInTheDocument()
    expect(within(synthetic).getByText('Synthetic')).toBeInTheDocument()
    // A real engine still shows, since it adds information, by the name the
    // Data sources page gives it rather than the raw type key.
    const real = within(health).getByText('Demo warehouse').closest('a') as HTMLElement
    expect(within(real).getByText('ClickHouse')).toBeInTheDocument()
    expect(within(real).queryByText('clickhouse')).not.toBeInTheDocument()
    // The status is a toned chip (the check is months old here, so "Stale").
    expect(
      within(real).getByText('Stale').closest('[data-slot="chip"]'),
    ).toHaveAttribute('data-tone', 'warning')
  })
})

describe('OverviewPage — source freshness in Source health (F16, #269)', () => {
  it('flags the late source and names the late scan', async () => {
    mockFetch({
      sources: [makeSource({ id: 's-1', name: 'Events warehouse', project_id: null })],
      freshness: [
        {
          id: 'scan-1',
          name: 'App events',
          data_source_id: 's-1',
          freshness: {
            status: 'late',
            lag_seconds: 7 * 3600,
            last_event_at: hoursAgo(7),
            last_collection_at: hoursAgo(0),
            expected_by: hoursAgo(4),
          },
        },
      ],
    })
    renderOverview()

    const health = await screen.findByRole('region', { name: 'Source health' })
    const row = (await within(health).findByText('Events warehouse')).closest('a') as HTMLElement
    expect(await within(row).findByText('Data late · 7h')).toHaveAttribute('data-tone', 'warning')
    const late = screen.getByRole('list', { name: 'Late or overdue scans' })
    expect(within(late).getByRole('link', { name: 'App events' })).toHaveAttribute('href', '/p/demo/scans/scan-1')
  })
})

function makeShadow(index: number) {
  return {
    id: `shadow-${index}`,
    scan_config_id: 'scan-1',
    scan_config_name: 'App events',
    event_type_id: null,
    event_type_name: null,
    event_name: `undocumented_${index}`,
    observed_count: 10,
    first_seen_at: '2026-07-01T00:00:00Z',
    last_seen_at: '2026-07-02T00:00:00Z',
    status: 'new',
    accepted_event_id: null,
  }
}

function makeDead(index: number) {
  return {
    event_id: `dead-${index}`,
    name: `missing_${index}`,
    event_type_id: 'type-1',
    event_type_name: 'Screen',
    last_seen_at: null,
    created_at: '2026-01-01T00:00:00Z',
  }
}

function makeDrift(overrides: Record<string, unknown>) {
  return {
    id: 'drift-1',
    variable_id: 'var-1',
    variable_name: 'plan_id',
    event_id: 'event-1',
    event_name: 'checkout_started',
    scan_config_id: 'scan-1',
    kind: 'missing_required',
    detail: {},
    status: 'open',
    resolution_note: null,
    snoozed_until: null,
    resolved_at: null,
    resolved_by: null,
    detected_at: '2026-07-01T00:00:00Z',
    ...overrides,
  }
}

const SCANNED_JOB: LatestScanJob = {
  id: 'job-1',
  scan_config_id: 'scan-1',
  scan_name: 'Warehouse scan',
  status: 'completed',
  started_at: '2026-07-01T00:00:00Z',
  completed_at: '2026-07-01T00:05:00Z',
  created_at: '2026-07-01T00:00:00Z',
  error_message: null,
  result_summary: null,
}

describe('OverviewPage — what disagrees', () => {
  it('counts each bucket by its full list and shows at most five rows of it', async () => {
    const fetchSpy = mockFetch({
      // The server's first page of five, out of twelve new ones.
      shadow: { items: Array.from({ length: 5 }, (_, i) => makeShadow(i)), total: 12, new_count: 12 },
      // The dead-events endpoint returns its whole list; Home shows five.
      dead: { items: Array.from({ length: 7 }, (_, i) => makeDead(i)), total: 7, days: 30 },
      signals: Array.from({ length: 6 }, (_, index) => ({
        ...makeEventSignal(`event-${index}`),
        scope_name: `event_${index}`,
      })),
    })
    renderOverview()

    const undocumented = await screen.findByRole('region', { name: 'Undocumented' })
    expect(
      await within(undocumented).findByRole('link', { name: /^View all/ }),
    ).toHaveAttribute('href', '/p/demo/reconciliation')
    expect(within(undocumented).getAllByRole('link', { name: /^undocumented_/ })).toHaveLength(5)

    const missing = screen.getByRole('region', { name: 'Missing' })
    expect(await within(missing).findByRole('link', { name: /^View all/ })).toHaveAttribute(
      'href',
      '/p/demo/reconciliation',
    )
    expect(within(missing).getAllByRole('link', { name: /^missing_/ })).toHaveLength(5)

    // The Anomalies page's own number: the significant open signals.
    const changed = screen.getByRole('region', { name: 'Changed sharply' })
    expect(await within(changed).findByRole('link', { name: /^View all/ })).toHaveAttribute(
      'href',
      '/p/demo/anomalies',
    )
    expect(within(changed).getAllByText(/^Spike on Event · event_/)).toHaveLength(5)

    // The counts are in the bucket headings; the subtitle no longer repeats them.
    expect(
      screen.queryByText('12 undocumented events · 7 missing events · 6 changed sharply'),
    ).not.toBeInTheDocument()
    expect(within(undocumented).getByRole('heading')).toHaveTextContent('Undocumented12')
    // One short page of undocumented events, asked for with the list's filter.
    const shadowCalls = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .filter((url) => url.includes('/reconciliation/shadow-events'))
    expect(shadowCalls).toEqual(['/api/v1/projects/demo/reconciliation/shadow-events?status=new&limit=5'])
  })

  // Coverage (CoveragePage.test.tsx) reads "1 implemented event" for this shape.
  it('counts Missing as Coverage does, and says what it leaves out', async () => {
    mockFetch({
      dead: {
        items: [makeDead(0), { ...makeDead(1), name: '${action}' }],
        total: 2,
        days: 30,
      },
    })
    renderOverview()

    const missing = await screen.findByRole('region', { name: 'Missing' })
    expect(await within(missing).findByRole('link', { name: /^missing_0/ })).toBeInTheDocument()
    expect(within(missing).getByRole('heading')).toHaveTextContent(/^Missing1$/)
    expect(within(missing).queryByText('${action}')).not.toBeInTheDocument()
    expect(within(missing).getByText(/1 event with placeholder names hidden/)).toBeInTheDocument()
    expect(within(missing).getByRole('link', { name: 'see Reconciliation' })).toHaveAttribute(
      'href',
      '/p/demo/reconciliation',
    )
  })

  it('gives no all-clear when the only missing event is hidden', async () => {
    mockFetch({ dead: { items: [{ ...makeDead(0), name: '${action}' }], total: 1, days: 30 } })
    renderOverview()

    const missing = await screen.findByRole('region', { name: 'Missing' })
    expect(
      await within(missing).findByText(/1 event with placeholder names hidden/),
    ).toBeInTheDocument()
    expect(
      screen.queryByText('Nothing undocumented, missing or changed sharply.'),
    ).not.toBeInTheDocument()
  })

  it('says nothing about hidden events when none are hidden', async () => {
    mockFetch({ dead: { items: [makeDead(0)], total: 1, days: 30 } })
    renderOverview()

    const missing = await screen.findByRole('region', { name: 'Missing' })
    expect(await within(missing).findByRole('link', { name: /^View all/ })).toBeInTheDocument()
    expect(screen.queryByText(/placeholder names/)).not.toBeInTheDocument()
  })

  it('says a broken property as "event X lost property Y", ahead of the signals', async () => {
    mockFetch({
      drifts: {
        items: [
          makeDrift({ id: 'drift-new', kind: 'new_property', variable_name: 'coupon' }),
          makeDrift({}),
        ],
        total: 2,
      },
      signals: [makeEventSignal('event-9')],
    })
    renderOverview()

    const changed = await screen.findByRole('region', { name: 'Changed sharply' })
    const lost = await within(changed).findByRole('link', {
      name: /checkout_started lost property plan_id/,
    })
    expect(lost).toHaveAttribute('href', '/p/demo/variables')
    expect(within(changed).getByText('checkout_started sends a new property coupon')).toBeInTheDocument()
    expect(within(changed).getByRole('link', { name: '2 property changes' })).toHaveAttribute(
      'href',
      '/p/demo/variables',
    )
    // The bucket's own count stays the Anomalies page's.
    expect(within(changed).getByRole('link', { name: /^View all/ })).toBeInTheDocument()
    const rows = within(changed).getAllByRole('link').map((link) => link.textContent ?? '')
    expect(rows.findIndex((text) => text.includes('lost property'))).toBeLessThan(
      rows.findIndex((text) => text.includes('Spike on')),
    )
  })

  it('leaves a list that failed without a count', async () => {
    mockFetch({
      shadow: { items: [makeShadow(0)], total: 1, new_count: 1 },
      deadFails: true,
    })
    renderOverview()

    const undocumented = await screen.findByRole('region', { name: 'Undocumented' })
    expect(await within(undocumented).findByRole('heading')).toHaveTextContent('Undocumented1')
    const missing = screen.getByRole('region', { name: 'Missing' })
    expect(await within(missing).findByText('Could not load this list.')).toBeInTheDocument()
  })

  it('says when nothing disagrees', async () => {
    mockFetch({ summary: { latest_scan_job: SCANNED_JOB } })
    renderOverview()

    expect(
      await screen.findByText('Nothing undocumented, missing or changed sharply.'),
    ).toBeInTheDocument()
    expect(screen.getByText('No undocumented events.')).toBeInTheDocument()
    expect(screen.getByText('No missing events.')).toBeInTheDocument()
    // An empty bucket is one line and links to no list with nothing in it.
    const undocumented = screen.getByRole('region', { name: 'Undocumented' })
    expect(within(undocumented).queryByRole('link', { name: /^View all/ })).not.toBeInTheDocument()
  })

  it('gives no all-clear before any scan has run', async () => {
    // A tracking plan, no scan yet: every list is empty because nothing was read.
    mockFetch()
    renderOverview()

    expect(
      await screen.findByText('No scan has run yet, so nothing has been compared.'),
    ).toBeInTheDocument()
    expect(
      screen.queryByText('Nothing undocumented, missing or changed sharply.'),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Undocumented' })).not.toBeInTheDocument()
  })

  it('puts no zero over property changes when nothing else changed sharply', async () => {
    mockFetch({ drifts: { items: [makeDrift({})], total: 1 } })
    renderOverview()

    const changed = await screen.findByRole('region', { name: 'Changed sharply' })
    expect(
      await within(changed).findByRole('link', { name: /checkout_started lost property plan_id/ }),
    ).toBeInTheDocument()
    expect(within(changed).getByRole('link', { name: '1 property change' })).toBeInTheDocument()
    expect(within(changed).queryByRole('link', { name: /^View all/ })).not.toBeInTheDocument()
    expect(within(changed).getByRole('heading')).toHaveTextContent(/^Changed sharply$/)
  })

  it('leaves property changes out on a branch, where Properties does not list them', async () => {
    const fetchSpy = mockFetch({
      drifts: { items: [makeDrift({})], total: 1 },
      summary: { latest_scan_job: SCANNED_JOB },
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={AUTH_VALUE}>
          <ThemeProvider>
            <BranchContext.Provider value={{ branchId: 'branch-1', setBranchId: () => {}, slug: 'demo' }}>
              <MemoryRouter initialEntries={['/p/demo/overview']}>
                <Routes>
                  <Route path="/p/:slug/overview" element={<OverviewPage />} />
                </Routes>
              </MemoryRouter>
            </BranchContext.Provider>
          </ThemeProvider>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const missing = await screen.findByRole('region', { name: 'Missing' })
    expect(within(missing).getByText(/, on the main branch\.$/)).toBeInTheDocument()
    const changed = screen.getByRole('region', { name: 'Changed sharply' })
    expect(await within(changed).findByText('Nothing changed sharply.')).toBeInTheDocument()
    expect(within(changed).queryByText(/lost property/)).not.toBeInTheDocument()
    expect(fetchSpy.mock.calls.some(([input]) => String(input).includes('/property-drifts'))).toBe(
      false,
    )
  })
})

describe('OverviewPage — mine', () => {
  it('lists what I own or watch with its open signals, in a fixed number of requests', async () => {
    const fetchSpy = mockFetch({
      ownedEvents: [{ id: 'event-1', name: 'checkout_started' }],
      watchedEvents: [
        { id: 'event-1', name: 'checkout_started' },
        { id: 'event-2', name: 'search_opened' },
      ],
      watchedTypes: [
        { entity_type: 'event_type', entity_id: 'type-2', watching: true, muted: false, reasons: ['manual'] },
      ],
      typeOwners: [
        { id: 'o1', event_type_id: 'type-1', user_id: 'user-1', user_email: 'a@example.com', user_name: 'A', granted_by: null, created_at: '2026-01-01T00:00:00Z' },
        { id: 'o2', event_type_id: 'type-3', user_id: 'someone-else', user_email: 'b@example.com', user_name: 'B', granted_by: null, created_at: '2026-01-01T00:00:00Z' },
      ],
      eventTypes: [
        { id: 'type-1', name: 'Screen' },
        { id: 'type-2', name: 'Purchase' },
        { id: 'type-3', name: 'Not mine' },
      ],
      signals: [
        makeEventSignal('event-1'),
        { ...makeEventSignal('event-1'), bucket: '2026-07-01T01:00:00Z' },
      ],
    })
    renderOverview()

    const list = await screen.findByRole('list', { name: 'Mine' })
    const links = within(list).getAllByRole('link')
    // The event with open signals leads; the owner entry counts once.
    expect(links[0]).toHaveTextContent('checkout_started')
    expect(links[0]).toHaveTextContent('Event · owner')
    expect(links[0]).toHaveTextContent('2 open signals')
    expect(links[0]).toHaveAttribute('href', '/p/demo/events/all/event-1')
    expect(within(list).getByRole('link', { name: /search_opened/ })).toHaveTextContent('No open signals')
    expect(within(list).getByRole('link', { name: /^Screen/ })).toHaveAttribute('href', '/p/demo/event-types/type-1')
    expect(within(list).getByRole('link', { name: /^Purchase/ })).toHaveTextContent('Event type · watching')
    expect(within(list).queryByText('Not mine')).not.toBeInTheDocument()
    expect(links).toHaveLength(4)
    expect(screen.getByRole('link', { name: 'Owned events (1)' })).toHaveAttribute(
      'href',
      '/p/demo/events?owner=me',
    )

    const mineCalls = fetchSpy.mock.calls
      .map(([input]) => String(input))
      .filter((url) => /\/events\?|\/subscriptions|\/event-type-owners|\/event-types$/.test(url))
    expect(mineCalls.sort()).toEqual([
      '/api/v1/projects/demo/event-type-owners',
      '/api/v1/projects/demo/event-types',
      // The list endpoint's own default page, so catalog order cannot hide an
      // owned event with open signals behind twenty quiet ones.
      '/api/v1/projects/demo/events?owner=me&limit=200',
      '/api/v1/projects/demo/events?watched=true&limit=200',
      '/api/v1/projects/demo/subscriptions?entity_type=event_type',
    ])
  })

  it('says how to fill it when I own and watch nothing', async () => {
    mockFetch()
    renderOverview()

    expect(
      await screen.findByText(/Watch an event or an event type, or become its owner/),
    ).toBeInTheDocument()
  })
})

describe('OverviewPage — layout', () => {
  it('names a single stale source once, in Start here, not again in a banner', async () => {
    mockFetch({
      sources: [makeSource({ id: 's-old', name: 'Old warehouse', project_id: null })],
    })
    renderOverview()

    const link = await screen.findByRole('link', { name: /Check data source Old warehouse/ })
    expect(link).toHaveAttribute('href', '/settings/data-sources/s-old')
    expect(screen.queryByRole('region', { name: /needs? attention/ })).not.toBeInTheDocument()
  })

  it('raises no Start here row for a source whose scans are fresh, however old its test', async () => {
    mockFetch({
      sources: [
        makeSource({
          id: 's-scanned',
          name: 'Scanned warehouse',
          project_id: null,
          last_successful_scan_at: new Date(Date.now() - 3600_000).toISOString(),
        }),
      ],
    })
    renderOverview()

    await screen.findByRole('region', { name: 'What disagrees' })
    expect(screen.queryByRole('link', { name: /Check data source|Check \d+ data sources/ })).not.toBeInTheDocument()
    expect(screen.queryByText('Stale')).not.toBeInTheDocument()
  })

  it('says the last test failed when it did', async () => {
    mockFetch({
      sources: [
        makeSource({
          id: 's-bad',
          name: 'Broken warehouse',
          project_id: null,
          last_test_status: 'failed',
          last_successful_scan_at: new Date(Date.now() - 3600_000).toISOString(),
        }),
      ],
    })
    renderOverview()

    const link = await screen.findByRole('link', { name: /Check data source Broken warehouse/ })
    expect(link).toHaveTextContent('The last test of this data source failed.')
    expect(link).not.toHaveTextContent('out of date')
  })

  it('says not tested or scanned when nothing has seen the source for longer than the window', async () => {
    mockFetch({
      sources: [makeSource({ id: 's-old', name: 'Old warehouse', project_id: null })],
    })
    renderOverview()

    const link = await screen.findByRole('link', { name: /Check data source Old warehouse/ })
    expect(link).toHaveTextContent(/has not been tested or scanned for \d+ days/)
    expect(link).not.toHaveTextContent('failed')
  })

  it('keeps the data-source banner and Start here row hidden when the sources query errors', async () => {
    mockFetch({ sourcesFail: true })
    renderOverview()

    expect(await screen.findByRole('heading', { name: 'Home' })).toBeInTheDocument()
    await screen.findByRole('region', { name: 'What disagrees' })
    expect(screen.queryByRole('region', { name: /needs? attention/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /Check data source|Check \d+ data sources/ })).not.toBeInTheDocument()
  })

  it('sends several attention sources to the data sources list with no banner', async () => {
    mockFetch({
      sources: [
        makeSource({ id: 's-a', name: 'Warehouse A', project_id: null }),
        makeSource({ id: 's-b', name: 'Warehouse B', project_id: null }),
      ],
    })
    renderOverview()

    expect(await screen.findByRole('link', { name: /Check 2 data sources/ })).toHaveAttribute(
      'href',
      '/settings/data-sources',
    )
    expect(screen.queryByRole('region', { name: /needs? attention/ })).not.toBeInTheDocument()
  })

  it('keeps the Start here source row when the signals query fails', async () => {
    mockFetch({
      signalsFail: true,
      sources: [makeSource({ id: 's-old', name: 'Old warehouse', project_id: null })],
    })
    renderOverview()

    expect(
      await screen.findByRole('link', { name: /Check data source Old warehouse/ }),
    ).toBeInTheDocument()
  })

  it('keeps the Start here source row when the project summary fails', async () => {
    mockFetch({
      projectFail: true,
      sources: [makeSource({ id: 's-old', name: 'Old warehouse', project_id: null })],
    })
    renderOverview()

    expect(
      await screen.findByRole('link', { name: /Check data source Old warehouse/ }),
    ).toBeInTheDocument()
  })

  it('says what each headline number counts next to its caption', async () => {
    mockFetch()
    renderOverview()

    expect(await screen.findByText('· in the plan')).toBeInTheDocument()
    expect(screen.getByText('· found by scans')).toBeInTheDocument()
    expect(screen.getByText('· any scope')).toBeInTheDocument()
  })

  it('lists a failing source before a stale one in Source health', async () => {
    mockFetch({
      sources: [
        makeSource({ id: 's-ok', name: 'Aaa stale', project_id: null }),
        makeSource({ id: 's-bad', name: 'Zzz broken', project_id: null, last_test_status: 'failed' }),
      ],
    })
    renderOverview()

    const panel = await screen.findByRole('region', { name: 'Source health' })
    await within(panel).findByText('Zzz broken')
    const text = panel.textContent ?? ''
    expect(text.indexOf('Zzz broken')).toBeLessThan(text.indexOf('Aaa stale'))
    expect(within(panel).getByText('Failing')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /needs? attention/ })).not.toBeInTheDocument()
  })

  it("keeps another project's stale source out of Start here and Source health", async () => {
    mockFetch({
      sources: [makeSource({ id: 's-other', name: 'Other project source', project_id: 'project-2' })],
    })
    renderOverview()

    await screen.findByRole('region', { name: 'What disagrees' })
    expect(screen.queryByText('Other project source')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /Check data source|Check \d+ data sources/ })).not.toBeInTheDocument()
  })

  it('puts the stat strip above the lists it summarises', async () => {
    mockFetch()
    renderOverview()

    const strip = (await screen.findByText('Active events')).closest('dl') as HTMLElement
    const buckets = await screen.findByRole('region', { name: 'What disagrees' })
    expect(strip.compareDocumentPosition(buckets) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('collapses an empty Mine to one line without a panel', async () => {
    mockFetch()
    renderOverview()

    expect(await screen.findByText(/Watch an event or an event type/)).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Mine' })).not.toBeInTheDocument()
  })
})

describe('OverviewPage — first scan block', () => {
  it('sits above the checklist after a scan and opens the replay flow from its prompt', async () => {
    mockFetch({
      summary: { latest_scan_job: SCANNED_JOB },
      shadow: { items: [], total: 4, new_count: 4 },
      dead: { items: [], total: 2, days: 30 },
    })
    renderOverview()
    const block = (await screen.findByRole('heading', { name: 'Your first scan' })).closest('section')!
    const checklistNode = await screen.findByRole('heading', { name: 'Get started' })
    expect(
      block.compareDocumentPosition(checklistNode) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    fireEvent.click(await screen.findByRole('button', { name: /Replay the last 30 days/ }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('is not shown before a scan has run', async () => {
    mockFetch()
    renderOverview()
    await screen.findByRole('heading', { name: 'Home' })
    expect(screen.queryByRole('heading', { name: 'Your first scan' })).not.toBeInTheDocument()
  })

  it.each(['failed', 'running'] as const)('is not shown while the latest scan is %s', async (status) => {
    mockFetch({ summary: { latest_scan_job: { ...SCANNED_JOB, status } } })
    renderOverview()
    await screen.findByRole('heading', { name: 'Home' })
    expect(screen.queryByRole('heading', { name: 'Your first scan' })).not.toBeInTheDocument()
  })

  it('is not shown in a demo project, whose welcome panel covers it', async () => {
    mockFetch({ summary: { latest_scan_job: SCANNED_JOB }, project: { is_demo: true } })
    renderOverview()
    await screen.findByRole('heading', { name: 'Home' })
    expect(screen.queryByRole('heading', { name: 'Your first scan' })).not.toBeInTheDocument()
  })
})

describe('OverviewPage when a request fails', () => {
  function failing(pattern: RegExp, opts?: MockOpts) {
    const fetchSpy = mockFetch(opts)
    const base = fetchSpy.getMockImplementation()!
    fetchSpy.mockImplementation(async (input, init) =>
      pattern.test(String(input))
        ? new Response(JSON.stringify({ detail: 'boom' }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          })
        : base(input, init))
  }

  it('claims no missing data when the project itself failed to load', async () => {
    failing(/\/projects\/demo(\?|$)/)
    renderOverview()

    expect(await screen.findByText('Home unavailable')).toBeInTheDocument()
    expect(screen.queryByText('No volume data yet.')).not.toBeInTheDocument()
    expect(screen.queryByText('No event volume in the last 48 hours.')).not.toBeInTheDocument()
    expect(screen.queryByText('No recent activity.')).not.toBeInTheDocument()
  })

  it('shows a dash, not a skeleton, for signals that failed to load', async () => {
    failing(/signals/i)
    renderOverview()

    const tile = (await screen.findByText('Significant signals')).closest('a')!
    await waitFor(() => expect(tile).toHaveTextContent('—'))
  })

  it('keeps the rest of Mine and offers a retry when one list fails', async () => {
    failing(/event-type-owners/, { ownedEvents: [{ id: 'event-1', name: 'checkout_started' }] })
    renderOverview()

    const list = await screen.findByRole('list', { name: 'Mine' })
    expect(within(list).getByText('checkout_started')).toBeInTheDocument()
    const alert = screen.getByText('Could not load all of what you own or watch').closest('[role="alert"]')
    expect(within(alert as HTMLElement).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })
})
