import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  createMemoryRouter,
  createRoutesFromElements,
  Link,
  MemoryRouter,
  Outlet,
  Route,
  RouterProvider,
  Routes,
  useLocation,
} from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import { projectAnomalySettingsKey } from '@/lib/queryKeys'
import ProjectSettingsPage from './ProjectSettingsPage'
import { at } from '@/test/at'
import { recordUnhandledFetch } from '@/test/fetchGuard'
import {
  matchProjectFallbackFetch,
  mockJsonResponse,
  ownerAuthValue,
  projectSettingsRoutes,
} from '@/test/projectSettings.test-helpers'

// CodeMirror needs real layout measurement that jsdom can't provide and
// tokenizes SQL across many spans. Stub it with a plain textarea that exposes
// the value, keeping the suite deterministic and editor content settable.
vi.mock('@uiw/react-codemirror', () => ({
  default: ({
    value,
    onChange,
    placeholder,
  }: {
    value: string
    onChange: (v: string) => void
    placeholder?: string
  }) => (
    <textarea
      value={value}
      onChange={e => onChange(e.target.value)}
      placeholder={placeholder}
    />
  ),
}))

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ProjectSettingsPage — routing, monitoring and meta fields', () => {
  it('redirects the legacy general tab to the takeover settings area', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockJsonResponse({}))

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={ownerAuthValue()}>
          <MemoryRouter initialEntries={['/p/demo/settings/general']}>
            <Routes>
              {projectSettingsRoutes()}
              <Route path="/settings/project/general" element={<div>Takeover general</div>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Takeover general')).toBeInTheDocument()
  })

  it('redirects an old /settings/<surface> link to the top-level route, keeping its anchors', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockJsonResponse({}))

    function Probe() {
      const location = useLocation()
      return <div>{`at ${location.pathname}${location.search}${location.hash}`}</div>
    }

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={['/p/demo/settings/alerting/dlv-1?item=event%3Ae1&incident=g1#row']}>
          <Routes>
            <Route path="/p/:slug/settings/:tab/:itemId" element={<ProjectSettingsPage />} />
            <Route path="/p/:slug/alerting/:itemId" element={<Probe />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText('at /p/demo/alerting/dlv-1?item=event%3Ae1&incident=g1#row'),
    ).toBeInTheDocument()
  })

  it('shows a page skeleton while the surface loads and no "settings" signpost (#238)', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockJsonResponse([]))

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={ownerAuthValue()}>
          <MemoryRouter initialEntries={['/p/demo/branches']}>
            <Routes>
              {projectSettingsRoutes()}
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    // The chunk is lazy, so the first paint is the page-shaped skeleton.
    expect(screen.getByRole('status')).toHaveTextContent('Loading page…')
    expect(screen.queryByText(/Project operations/)).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /settings/i })).not.toBeInTheDocument()
  })

  it('loads and updates shared monitoring settings on the monitoring tab', async () => {
    let settings = {
      id: 'settings-1',
      project_id: 'project-1',
      anomaly_detection_enabled: true,
      detect_project_total: true,
      detect_event_types: true,
      detect_events: false,
      baseline_window_buckets: 21,
      min_history_buckets: 9,
      sigma_threshold: 4.5,
      min_expected_count: 25,
      recent_signal_window_hours: 36,
      anomaly_ingestion_settling_minutes: 120,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    }
    const patchBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/anomaly-settings') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse(settings)
      }

      if (url.endsWith('/api/v1/projects/demo/anomaly-settings') && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patchBodies.push(body)
        settings = { ...settings, ...body }
        return mockJsonResponse(settings)
      }

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/settings/monitoring']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // one name for this surface. It used to head itself
    // "Monitoring" while its only card called itself "Anomaly Detection" and the
    // buttons leading here said "Detection settings" — three names, one thing.
    expect(await screen.findByRole('heading', { name: 'Detection settings' })).toBeInTheDocument()
    expect(await screen.findByText('Detection')).toBeInTheDocument()
    expect(screen.queryByText('Anomaly Detection')).toBeNull()
    expect(screen.getByText('Enabled')).toBeInTheDocument()
    expect(screen.getAllByDisplayValue('21')[0]).toBeInTheDocument()
    expect(screen.getAllByDisplayValue('9')[0]).toBeInTheDocument()
    expect(screen.getAllByDisplayValue('4.5')[0]).toBeInTheDocument()
    expect(screen.getAllByDisplayValue('25')[0]).toBeInTheDocument()
    expect(screen.getAllByDisplayValue('36')[0]).toBeInTheDocument()

    fireEvent.click(screen.getByLabelText('Toggle signal detection'))
    // Turning detection off is confirmed first: it stops every new signal and
    // alert in the project.
    const confirmOff = await screen.findByRole('alertdialog', { name: 'Stop detecting anomalies in this project?' })
    fireEvent.click(within(confirmOff).getByRole('button', { name: 'Turn off detection' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    // Numeric settings are a draft saved together by "Save": saving
    // per field persisted every intermediate value as a live detection
    // setting, and the impact preview reads the same draft. Toggles still
    // save immediately.
    const sigma = screen.getAllByDisplayValue('4.5')[0]!
    fireEvent.change(sigma, { target: { value: '5.5' } })
    const settling = screen.getAllByDisplayValue('36')[0]!
    fireEvent.change(settling, { target: { value: '48' } })
    expect(patchBodies).not.toContainEqual(expect.objectContaining({ sigma_threshold: 5.5 }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => {
      expect(patchBodies).toContainEqual({ anomaly_detection_enabled: false })
      // Pins the wire field names: a typo here would 422 in production while a
      // display-only assertion stayed green.
      expect(patchBodies).toContainEqual(
        expect.objectContaining({ sigma_threshold: 5.5, recent_signal_window_hours: 48 }),
      )
    })
  })

  it.each([
    ['still to load', false],
    ['already cached', true],
  ])('drops a discarded detection draft when the next project is %s', async (_name, cached) => {
    const settingsOf = (project: string, sigma: number) => ({
      id: `settings-${project}`,
      project_id: project,
      anomaly_detection_enabled: true,
      detect_project_total: true,
      detect_event_types: true,
      detect_events: true,
      detect_metrics: true,
      baseline_window_buckets: 21,
      min_history_buckets: 9,
      sigma_threshold: sigma,
      min_expected_count: 25,
      recent_signal_window_hours: 36,
      anomaly_ingestion_settling_minutes: 120,
      holiday_country: null,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    })
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/demo/anomaly-settings')) return mockJsonResponse(settingsOf('demo', 3))
      if (url.endsWith('/other/anomaly-settings')) return mockJsonResponse(settingsOf('other', 4))
      if (url.includes('/scope-overrides')) return mockJsonResponse({ items: [], total: 0 })
      if (url.includes('/holiday-countries')) return mockJsonResponse([])
      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    if (cached) queryClient.setQueryData(projectAnomalySettingsKey('other'), settingsOf('other', 4))
    // A data router, because only there does the unsaved-changes prompt block.
    const router = createMemoryRouter(
      createRoutesFromElements(
        <Route element={<><Link to="/p/other/settings/monitoring">Switch project</Link><Outlet /></>}>
          {projectSettingsRoutes()}
        </Route>,
      ),
      { initialEntries: ['/p/demo/settings/monitoring'] },
    )
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    )

    fireEvent.change(await screen.findByDisplayValue('3'), { target: { value: '5' } })
    fireEvent.click(screen.getByRole('link', { name: 'Switch project' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))

    expect(await screen.findByDisplayValue('4')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/p/other/settings/monitoring')
    expect(screen.queryByDisplayValue('5')).not.toBeInTheDocument()
  })

  it('creates a meta field with a link template', async () => {
    let metaFields: unknown[] = []
    const postBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/meta-fields') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse(metaFields)
      }

      if (url.endsWith('/api/v1/projects/demo/meta-fields') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        postBodies.push(body)
        metaFields = [{
          id: 'mf-1',
          project_id: 'project-1',
          name: body.name,
          display_name: body.display_name,
          field_type: body.field_type,
          is_required: false,
          enum_options: null,
          default_value: null,
          link_template: body.link_template,
          order: 0,
        }]
        return mockJsonResponse(metaFields[0])
      }

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/meta-fields']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(at((await screen.findAllByRole('button', { name: 'New meta field' })), 0))

    const dialog = await screen.findByRole('dialog')
    const inputs = within(dialog).getAllByRole('textbox')
    fireEvent.change(at(inputs, 0), { target: { value: 'jira_key' } })
    fireEvent.change(at(inputs, 1), { target: { value: 'Jira Key' } })
    fireEvent.click(within(dialog).getByLabelText('Display as link'))
    fireEvent.change(within(dialog).getByLabelText('Link template'), {
      target: { value: 'https://tracker.example.com/issues/${value}' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create meta field' }))

    await waitFor(() => {
      expect(postBodies).toContainEqual({
        name: 'jira_key',
        display_name: 'Jira Key',
        field_type: 'string',
        is_required: false,
        allow_multiple: false,
        link_template: 'https://tracker.example.com/issues/${value}',
        sensitivity: 'none',
      })
    })

    expect(await screen.findByText('Link: https://tracker.example.com/issues/${value}')).toBeInTheDocument()
  })

  it('titles the meta-fields page to match the "Meta fields" sidebar entry', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/api/v1/projects/demo/meta-fields') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse([])
      }
      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/meta-fields']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // The heading confirms the destination to the user who clicked the
    // "Meta fields" sidebar item; "Schema & fields" promised a type's schema.
    expect(await screen.findByRole('heading', { level: 1, name: 'Meta fields' })).toBeInTheDocument()
    expect(screen.queryByText('Schema & fields')).not.toBeInTheDocument()
  })
})
