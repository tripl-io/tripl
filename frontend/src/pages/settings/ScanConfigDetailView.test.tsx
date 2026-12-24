import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { DemoScenarioProvider } from '@/demo/DemoScenarioProvider'
import {
  buildChapterSteps,
  initialScenarioState,
  readScenarioState,
  writeScenarioState,
} from '@/demo/scenarioModel'
import { liveLoopState } from '@/demo/scenarioTestState'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import type { Project, ScanConfig } from '@/types'
import ProjectScansPage from '../ProjectScansPage'
import { ScanConfigDetail } from './ScanConfigDetailView'
import { at } from '@/test/at'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'

// CodeMirror (pulled in by the configuration tab) needs layout jsdom can't give.
vi.mock('@uiw/react-codemirror', () => ({
  default: ({ value }: { value: string }) => <textarea readOnly value={value} />,
}))

vi.mock('@/hooks/useBranch', () => ({
  useActiveBranchId: () => null,
}))

const SLUG = 'demo'
const STEPS = buildChapterSteps(SLUG, 'live-loop', initialScenarioState())
const RUN_SCAN_INSTRUCTION = STEPS[0].instruction
const WATCH_SCAN_INSTRUCTION = at(STEPS, 1).instruction

/**
 * Radix tabs select on mouse-down (and on focus), not on click, so a bare
 * `fireEvent.click` never reaches them.
 */
function selectTab(tab: HTMLElement) {
  fireEvent.mouseDown(tab, { button: 0, ctrlKey: false })
  fireEvent.click(tab)
}

function mockJsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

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

const scanConfig: ScanConfig = {
  id: 'scan-1',
  data_source_id: 'ds-1',
  project_id: 'p-1',
  event_type_id: null,
  name: 'Main scan',
  base_query: 'SELECT * FROM analytics.events',
  event_type_column: null,
  time_column: 'created_at',
  event_name_format: null,
  json_value_paths: [],
  event_group_rules: [],
  metric_breakdown_columns: [],
  metric_breakdown_values_limit: null,
  distribution_drift_fields: [],
  cardinality_threshold: 100,
  interval: '1h',
  replay_chunk_interval: '1h',
  scan_lookback_hours: null,
  auto_create_events: true,
  scan_row_limit: null,
  metrics_row_limit: null,
  app_version_column: null,
  app_version_keep_releases: null,
  app_version_prerelease_pattern: null,
  app_version_active_share_min: null,
  platform_column: null,
  setup_preset: 'custom',
  monitoring_enabled: true,
  freshness: {
    status: 'unknown',
    lag_seconds: null,
    last_event_at: null,
    last_collection_at: null,
    expected_by: null,
  },
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const job = (id: string, status: string) => ({
  id,
  scan_config_id: 'scan-1',
  status,
  started_at: '2026-02-01T00:00:00Z',
  completed_at: null,
  result_summary: null,
  error_message: null,
  created_at: '2026-02-01T00:00:00Z',
  updated_at: '2026-02-01T00:00:00Z',
})

/**
 * The run endpoint answers with `job-new`; the feed already carries an unrelated
 * `job-tick` — the job the demo's own runtime tick would have produced — so a
 * coach mark on the feed proves the *user's* run was singled out.
 */
function setupFetch(runCalls: { method: string; url: string }[] = []) {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    const method = (init?.method ?? 'GET').toUpperCase()
    if (url.includes('/platform-presence')) {
      return mockJsonResponse({ scan_config_id: 'scan-1', platform_column: null, platforms: [], items: [] })
    }
    if (url.includes('/scans/scan-1/run')) {
      runCalls.push({ method, url })
      return mockJsonResponse(job('job-new', 'pending'))
    }
    // The scenario's own watch polls one job by id.
    if (url.includes('/scans/scan-1/jobs/')) return mockJsonResponse(job('job-new', 'running'))
    // Before the POST nothing is running, or Run now would be off (#247);
    // after it, the user's run heads the feed above the tick's own job.
    if (url.includes('/scans/scan-1/jobs')) {
      return mockJsonResponse(
        runCalls.length > 0
          ? [job('job-new', 'running'), job('job-tick', 'completed')]
          : [job('job-tick', 'completed')],
      )
    }
    if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([scanConfig])
    if (url.includes('/data-sources')) return mockJsonResponse([])
    if (url.includes('event-types') || url.includes('eventTypes')) return mockJsonResponse([])
    if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
    if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
    const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
    if (ambient) return ambient
    throw recordUnhandledFetch(url)
  })
}

function renderDetail(project: Project, auth: AuthContextValue | null = null) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={[`/p/${SLUG}/scans/scan-1`]}>
          <DemoScenarioProvider project={project} pollIntervalMs={10}>
            <ScanConfigDetail slug={SLUG} scanConfigId="scan-1" />
          </DemoScenarioProvider>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('ScanConfigDetail — role gating', () => {
  it('lets an editor run the scan but shows the configuration read-only', async () => {
    setupFetch()
    renderDetail(demoProject({ is_demo: false }), {
      user: {
        id: 'editor-1',
        email: 'editor@example.com',
        name: 'Editor',
        role: 'member',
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
    })

    expect(await screen.findByRole('button', { name: /Run now/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()

    selectTab(screen.getByRole('tab', { name: 'Configuration' }))
    const panel = await screen.findByRole('tabpanel')
    expect(within(panel).getByRole('note')).toHaveTextContent(
      'Only an owner can change, replay or delete a scan.',
    )
    expect(within(panel).queryByRole('button', { name: /Save/ })).not.toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: /Delete/ })).not.toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: /Replay/ })).not.toBeInTheDocument()
    // The schema lookup behind SQL autocomplete is editor-scoped on a route this
    // user cannot edit through, and read-only SQL has no use for it anyway.
    const fetched = vi.mocked(globalThis.fetch).mock.calls.map(([input]) => String(input))
    expect(fetched.some(url => url.includes('/schema'))).toBe(false)
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  window.localStorage.clear()
})

describe('ScanConfigDetail — header status wording', () => {
  it('heads a successful scan "Succeeded", the same word the run row uses — never "Healthy"', async () => {
    // The header read its label from STATUS_META, which mapped `ok` → "Healthy",
    // while the run pill two lines below read SCAN_RUN_STATUS and said
    // "Succeeded" — one run, two words. "Healthy" is also the Monitors lexeme,
    // and a scan has no alert rule to be healthy or firing about.
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/platform-presence')) {
        return mockJsonResponse({ scan_config_id: 'scan-1', platform_column: null, platforms: [], items: [] })
      }
      if (url.includes('/scans/scan-1/jobs')) {
        return mockJsonResponse([
          { ...job('job-ok', 'completed'), completed_at: '2026-02-01T00:00:10Z' },
        ])
      }
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([scanConfig])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types') || url.includes('eventTypes')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderDetail(demoProject({ is_demo: false }))

    // Scope to the header line so the run table's own pill cannot satisfy this.
    const heading = await screen.findByRole('heading', { name: 'Main scan' })
    await waitFor(() => {
      expect(within(heading.parentElement!).getByText('Succeeded')).toBeInTheDocument()
    })
    // The negative assertion is the point: "Healthy" must not appear on any
    // scan surface (statusLexicon reserves it for monitors).
    expect(screen.queryByText('Healthy')).toBeNull()
  })
})

describe('ScanConfigDetail — a scan that does not exist (#237)', () => {
  it('says "Scan not found" with the way back to Scans, not an error', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types') || url.includes('eventTypes')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })

    renderDetail(demoProject({ is_demo: false }))

    expect(await screen.findByRole('heading', { name: 'Scan not found' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to Scans' })).toHaveAttribute('href', '/p/demo/scans')
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('ScanConfigDetail — the way back', () => {
  it('heads the page with a real link to Data, like every other detail page', async () => {
    // It was a button drawing a "←" glyph, so it could not be opened in a new
    // tab and looked unlike the back link on the sibling Plan pages.
    setupFetch()
    renderDetail(demoProject({ is_demo: false }))

    expect(await screen.findByRole('heading', { level: 1, name: 'Main scan' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Scans' })).toHaveAttribute('href', '/p/demo/scans')
  })
})

describe('ScanConfigDetail — Run now while a run is in flight (#247)', () => {
  it('turns Run now off and says Running… while the latest run is active', async () => {
    const runCalls: { method: string; url: string }[] = []
    setupFetch(runCalls)
    renderDetail(demoProject({ is_demo: false }))

    fireEvent.click(await screen.findByRole('button', { name: /Run now/i }))

    const running = await screen.findByRole('button', { name: /Running…/ })
    expect(running).toBeDisabled()
    expect(runCalls).toHaveLength(1)
  })
})

describe('ScanConfigDetail — coached demo scenario', () => {
  it('binds the scenario to the ScanJob the run POST returned', async () => {
    const runCalls: { method: string; url: string }[] = []
    setupFetch(runCalls)
    writeScenarioState(SLUG, liveLoopState('live-loop/run-scan', { engaged: true }))
    renderDetail(demoProject())

    fireEvent.click(await screen.findByRole('button', { name: /Run now/i }))

    await waitFor(() => expect(readScenarioState(SLUG).chapters['live-loop']?.step).toBe('live-loop/watch-scan'))
    expect(at(runCalls, 0).method).toBe('POST')
    // The artifact is the job this POST returned — not any job in the feed.
    expect(readScenarioState(SLUG).chapters['live-loop']?.artifacts).toMatchObject({
      scanConfigId: 'scan-1',
      scanJobId: 'job-new',
    })
  })

  it('coaches Run now, then the one feed row carrying the user\'s own run', async () => {
    setupFetch()
    writeScenarioState(SLUG, liveLoopState('live-loop/run-scan', { engaged: true }))
    renderDetail(demoProject())

    // Step 1 points at the action that starts the chain.
    expect(await screen.findByRole('note')).toHaveTextContent(RUN_SCAN_INSTRUCTION)

    fireEvent.click(screen.getByRole('button', { name: /Run now/i }))

    // Step 2 moves onto the run history — one mark, on job-new, never on the
    // tick's own job-tick row.
    await waitFor(() => expect(screen.getByRole('note')).toHaveTextContent(WATCH_SCAN_INSTRUCTION))
    expect(screen.getAllByRole('note')).toHaveLength(1)
  })

  it('leaves a non-demo project untouched: no coach mark, no scenario', async () => {
    setupFetch()
    renderDetail(demoProject({ is_demo: false }))

    fireEvent.click(await screen.findByRole('button', { name: /Run now/i }))

    await waitFor(() => expect(screen.getByText('Main scan')).toBeInTheDocument())
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
    expect(window.localStorage.getItem(`tripl-demo-scenario:${SLUG}`)).toBeNull()
  })
})

describe('ScanConfigDetail — unsaved configuration edits', () => {
  const owner: AuthContextValue = {
    user: {
      id: 'owner-1',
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

  function renderAt(path: string) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={owner}>
          <MemoryRouter initialEntries={[path]}>
            <DemoScenarioProvider project={demoProject({ is_demo: false })} pollIntervalMs={10}>
              <ScanConfigDetail slug={SLUG} scanConfigId="scan-1" />
            </DemoScenarioProvider>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
  }

  it('jumps between the ends of the tab strip with End and Home', async () => {
    setupFetch()
    renderAt(`/p/${SLUG}/scans/scan-1`)

    const overview = await screen.findByRole('tab', { name: 'Overview' })
    fireEvent.keyDown(overview, { key: 'End' })

    // Radix moves focus on the next tick. Activation is manual (a switch can
    // raise the unsaved-changes dialog), so Enter selects the focused tab.
    const configuration = screen.getByRole('tab', { name: 'Configuration' })
    await waitFor(() => expect(configuration).toHaveFocus())
    fireEvent.keyDown(configuration, { key: 'Enter' })
    expect(configuration).toHaveAttribute('aria-selected', 'true')

    fireEvent.keyDown(configuration, { key: 'Home' })
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Overview' })).toHaveFocus())
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Overview' }), { key: 'Enter' })
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true'))
  })

  it('opens on the tab the URL names, so a reload keeps the reader on Configuration', async () => {
    setupFetch()
    renderAt(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    expect(await screen.findByRole('tab', { name: 'Configuration' })).toHaveAttribute('aria-selected', 'true')
    expect(await screen.findByLabelText('Name')).toHaveValue('Main scan')
  })

  it('asks before a tab switch unmounts edited configuration, and keeps it on Cancel', async () => {
    setupFetch()
    renderAt(`/p/${SLUG}/scans/scan-1`)

    selectTab(await screen.findByRole('tab', { name: 'Configuration' }))
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Renamed scan' } })

    selectTab(screen.getByRole('tab', { name: 'Overview', hidden: true }))
    const confirm = await screen.findByRole('alertdialog', { name: 'Leave without saving?' })
    fireEvent.click(within(confirm).getByRole('button', { name: 'Keep editing' }))

    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(screen.getByRole('tab', { name: 'Configuration' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByLabelText('Name')).toHaveValue('Renamed scan')

    selectTab(screen.getByRole('tab', { name: 'Overview' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true'),
    )
  })

  it('keeps an edit typed while a save was in flight unsaved', async () => {
    const saveable = { ...scanConfig, event_type_column: 'event_name' }
    let answerSave: (response: Response) => void = () => {}
    let saveSent = false
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/projects/demo/scans/scan-1') && method === 'PATCH') {
        saveSent = true
        return new Promise<Response>(resolve => {
          answerSave = resolve
        })
      }
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([saveable])
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(`${method} ${url}`)
    })
    renderAt(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Sent name' } })
    fireEvent.click(at(screen.getAllByRole('button', { name: 'Save' }), 0))
    await waitFor(() => expect(saveSent).toBe(true))
    // Typed after the request left, before it answered.
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Typed during save' } })
    answerSave(mockJsonResponse({ ...saveable, name: 'Sent name' }))
    // The save answered, but the form no longer holds what it sent: "Saved."
    // would be a claim about text that is not on screen.
    expect(await screen.findByText('Unsaved changes.')).toBeInTheDocument()
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument()

    selectTab(screen.getByRole('tab', { name: 'Overview' }))
    expect(
      await screen.findByRole('alertdialog', { name: 'Leave without saving?' }),
    ).toBeInTheDocument()
  })

  /** Two saveable scans, every PATCH recorded, and the list answer replaceable. */
  function setupTwoScans() {
    const first: ScanConfig = { ...scanConfig, event_type_column: 'event_name' }
    const second: ScanConfig = {
      ...first,
      id: 'scan-2',
      name: 'Second scan',
      base_query: 'SELECT * FROM analytics.second',
    }
    const patches: { url: string; body: unknown }[] = []
    const list = { answer: () => mockJsonResponse([first, second]) }
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const target = [first, second].find(sc => url.endsWith(`/projects/demo/scans/${sc.id}`))
      if (target && method === 'PATCH') {
        const body = JSON.parse(String(init?.body)) as Partial<ScanConfig>
        patches.push({ url, body })
        return mockJsonResponse({ ...target, ...body })
      }
      if (target && method === 'GET') return mockJsonResponse(target)
      if (url.endsWith('/projects/demo/scans')) return list.answer()
      if (/\/scans\/scan-[12]\/jobs/.test(url)) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(`${method} ${url}`)
    })
    return { first, second, patches, list }
  }

  function renderPage(path: string) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={owner}>
          <MemoryRouter initialEntries={[path]}>
            <DemoScenarioProvider project={demoProject({ is_demo: false })} pollIntervalMs={10}>
              <Link to={`/p/${SLUG}/scans/scan-2?tab=configuration`}>Go to second</Link>
              <Routes>
                <Route path="/p/:slug/scans/:scanId" element={<ProjectScansPage />} />
              </Routes>
            </DemoScenarioProvider>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    return queryClient
  }

  it('shows and saves the scan the URL names after moving from another one', async () => {
    const { patches } = setupTwoScans()
    renderPage(`/p/${SLUG}/scans/scan-1?tab=configuration`)
    expect(await screen.findByLabelText('Name')).toHaveValue('Main scan')

    fireEvent.click(screen.getByRole('link', { name: 'Go to second' }))
    expect(await screen.findByRole('heading', { level: 1, name: 'Second scan' })).toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveValue('Second scan')

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Second, renamed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(patches).toHaveLength(1))
    expect(at(patches, 0).url).toMatch(/\/scans\/scan-2$/)
    expect(at(patches, 0).body).toEqual({ name: 'Second, renamed' })
  })

  it('does not carry an open replay dialog over to another scan', async () => {
    setupTwoScans()
    renderPage(`/p/${SLUG}/scans/scan-1?tab=configuration`)
    fireEvent.click(await screen.findByRole('button', { name: /Replay a period/ }))
    expect(await screen.findByRole('dialog', { name: 'Replay a past period' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('link', { name: 'Go to second', hidden: true }))
    expect(await screen.findByRole('heading', { level: 1, name: 'Second scan' })).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('sends only what each save changed, and the naming answer as a whole', async () => {
    const { patches } = setupTwoScans()
    renderPage(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Renamed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Saved.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Event names and grouping/ }))
    fireEvent.change(screen.getByLabelText('Event name format'), { target: { value: '{action}' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(patches).toHaveLength(2))

    expect(patches.map(patch => patch.body)).toEqual([
      { name: 'Renamed' },
      {
        setup_preset: 'custom',
        event_type_id: null,
        event_name_column: null,
        properties_column: null,
        event_type_column: 'event_name',
        event_name_format: '{action}',
      },
    ])
  })

  it('clears the event type Event + properties was given on save when switched back to custom', async () => {
    // As the backend does it: an empty event type under the preset becomes the
    // preset's own, and only an explicit null takes it off again.
    let server: ScanConfig = {
      ...scanConfig,
      event_type_column: 'event_name',
      event_name_column: 'event_name',
      properties_column: 'props',
    }
    const patches: Partial<ScanConfig>[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/projects/demo/scans/scan-1') && method === 'PATCH') {
        const body = JSON.parse(String(init?.body)) as Partial<ScanConfig>
        patches.push(body)
        server = { ...server, ...body }
        if (server.setup_preset === 'event_properties') server.event_type_id ??= 'et-events'
        return mockJsonResponse(server)
      }
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([server])
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(`${method} ${url}`)
    })
    renderPage(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    fireEvent.click(await screen.findByLabelText('Event + properties'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Saved.')).toBeInTheDocument()
    expect(server.event_type_id).toBe('et-events')

    fireEvent.click(screen.getByLabelText('Custom'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(patches).toHaveLength(2))
    expect(at(patches, 1)).toMatchObject({ setup_preset: 'custom', event_type_id: null })
    expect(server.event_type_id).toBeNull()
  })

  it.each(['Discard', 'a tab switch'])(
    'reopens on what was saved after %s when the refetch behind the save failed',
    async way => {
      const { patches, list } = setupTwoScans()
      renderPage(`/p/${SLUG}/scans/scan-1?tab=configuration`)
      fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Renamed' } })
      list.answer = () => new Response(JSON.stringify({ detail: 'Bad gateway' }), {
        status: 502,
        headers: { 'Content-Type': 'application/json' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
      expect(await screen.findByText('Could not refresh this scan. Showing older data.')).toBeInTheDocument()
      expect(await screen.findByText('Saved.')).toBeInTheDocument()

      if (way === 'Discard') {
        fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Half-typed' } })
        fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
      } else {
        selectTab(screen.getByRole('tab', { name: 'Overview' }))
        await waitFor(() => expect(screen.queryByLabelText('Name')).not.toBeInTheDocument())
        selectTab(screen.getByRole('tab', { name: 'Configuration' }))
      }
      await waitFor(() => expect(screen.getByLabelText('Name')).toHaveValue('Renamed'))

      // The old name is an edit again, so it can be saved back.
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Main scan' } })
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
      await waitFor(() => expect(patches).toHaveLength(2))
      expect(at(patches, 1).body).toEqual({ name: 'Main scan' })
    },
  )

  it('keeps the page and its unsaved edits when a background refresh of the list fails', async () => {
    const { first, second, list } = setupTwoScans()
    const queryClient = renderPage(`/p/${SLUG}/scans/scan-1?tab=configuration`)
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Half-typed' } })

    list.answer = () => new Response(JSON.stringify({ detail: 'Bad gateway' }), {
      status: 502,
      headers: { 'Content-Type': 'application/json' },
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['scans', SLUG] }))

    expect(await screen.findByText('Could not refresh this scan. Showing older data.')).toBeInTheDocument()
    expect(screen.queryByText("Couldn't load this scan")).not.toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveValue('Half-typed')
    // Still guarded: the form never unmounted, so it never reported itself clean.
    selectTab(screen.getByRole('tab', { name: 'Overview' }))
    const confirm = await screen.findByRole('alertdialog', { name: 'Leave without saving?' })
    fireEvent.click(within(confirm).getByRole('button', { name: 'Keep editing' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())

    list.answer = () => mockJsonResponse([{ ...first }, { ...second }])
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.queryByText(/Could not refresh this scan/)).not.toBeInTheDocument())
    expect(screen.getByLabelText('Name')).toHaveValue('Half-typed')
  })

  it('offers a retry instead of the page when the first load of the list fails', async () => {
    const { list } = setupTwoScans()
    const answer = list.answer
    list.answer = () => new Response(JSON.stringify({ detail: 'Bad gateway' }), {
      status: 502,
      headers: { 'Content-Type': 'application/json' },
    })
    renderPage(`/p/${SLUG}/scans/scan-1`)
    expect(await screen.findByText("Couldn't load this scan")).toBeInTheDocument()

    list.answer = answer
    fireEvent.click(screen.getByRole('button', { name: /Retry|Try again/ }))
    expect(await screen.findByRole('heading', { level: 1, name: 'Main scan' })).toBeInTheDocument()
  })

  it('has one Save for the whole form, and says Saved. only until the next edit', async () => {
    const saveable = { ...scanConfig, event_type_column: 'event_name' }
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/projects/demo/scans/scan-1') && method === 'PATCH') {
        return mockJsonResponse({ ...saveable, name: 'Renamed' })
      }
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([saveable])
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(`${method} ${url}`)
    })
    renderAt(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    const name = await screen.findByLabelText('Name')
    // Nothing to save yet, so no Save bar: a disabled Save in an empty grey
    // strip read as a dead footer (#247).
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()

    fireEvent.change(name, { target: { value: 'Renamed' } })
    expect(screen.getAllByRole('button', { name: 'Save' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Saved.')).toBeInTheDocument()

    fireEvent.change(name, { target: { value: 'Renamed again' } })
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
    expect(screen.getByText('Unsaved changes.')).toBeInTheDocument()
  })

  it('discards edits back to the saved configuration (#247)', async () => {
    const saveable = { ...scanConfig, event_type_column: 'event_name' }
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([saveable])
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    renderAt(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Half-typed' } })
    expect(screen.getByText('Unsaved changes.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))

    expect(await screen.findByLabelText('Name')).toHaveValue(saveable.name)
    expect(screen.queryByText('Unsaved changes.')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
  })

  it('opens Replay from the header as a dialog, not from the Danger zone (#247)', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([scanConfig])
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    renderAt(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    const panel = await screen.findByRole('tabpanel')
    expect(within(panel).queryByRole('button', { name: /Replay/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Replay a period/ }))
    expect(await screen.findByRole('dialog', { name: 'Replay a past period' })).toBeInTheDocument()
  })

  it('takes a deleted scan out of the cached list before leaving', async () => {
    let deleted = false
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/projects/demo/scans/scan-1') && method === 'DELETE') {
        deleted = true
        return new Response(null, { status: 204 })
      }
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse(deleted ? [] : [scanConfig])
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(`${method} ${url}`)
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={owner}>
          <MemoryRouter initialEntries={[`/p/${SLUG}/scans/scan-1?tab=configuration`]}>
            <DemoScenarioProvider project={demoProject({ is_demo: false })} pollIntervalMs={10}>
              <ScanConfigDetail slug={SLUG} scanConfigId="scan-1" />
            </DemoScenarioProvider>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    const confirm = await screen.findByRole('alertdialog')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(deleted).toBe(true))
    await waitFor(() =>
      expect(queryClient.getQueryData<ScanConfig[]>(['scans', SLUG])?.map(sc => sc.id)).toEqual([]),
    )
    expect(queryClient.getQueryData(['scanJobs', SLUG, 'scan-1'])).toBeUndefined()
  })

  it('puts the scheduler\'s next metrics run in the header', async () => {
    const nextRunAt = new Date(Date.now() + 3 * 24 * 3_600_000 + 60_000).toISOString()
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/projects/demo/scans/scan-1')) {
        return mockJsonResponse({ ...scanConfig, last_metrics_run_at: null, next_metrics_run_at: nextRunAt })
      }
      if (url.endsWith('/projects/demo/scans')) return mockJsonResponse([scanConfig])
      if (url.includes('/platform-presence')) {
        return mockJsonResponse({ scan_config_id: 'scan-1', platform_column: null, platforms: [], items: [] })
      }
      if (url.includes('/scans/scan-1/jobs')) return mockJsonResponse([])
      if (url.includes('/scans/activity')) return mockJsonResponse({ window_from: '', window_to: '', items: [] })
      if (url.includes('/data-sources')) return mockJsonResponse([])
      if (url.includes('event-types')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo')) return mockJsonResponse(demoProject())
      if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) return mockJsonResponse(scanConfig)
      const ambient = matchAmbientGet(input, ['scans-activity', 'row-limits'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    renderAt(`/p/${SLUG}/scans/scan-1`)

    expect(await screen.findByText(/next in 3d/)).toBeInTheDocument()
  })

  it('switches tabs at once while nothing is edited', async () => {
    setupFetch()
    renderAt(`/p/${SLUG}/scans/scan-1?tab=configuration`)

    await screen.findByLabelText('Name')
    selectTab(screen.getByRole('tab', { name: 'Overview' }))
    expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })
})
