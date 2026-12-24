import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import ProjectScansPage from './ProjectScansPage'
import { at } from '@/test/at'
import { recordUnhandledFetch } from '@/test/fetchGuard'
import {
  clickFirstScanNewScan,
  matchProjectFallbackFetch,
  matchScanSourceGet,
  mockJsonResponse,
  ownerAuthValue,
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

describe('ProjectSettingsPage — scan creation', () => {
  it('creates a scan config from preview-driven picks', async () => {
    const postBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/preview') && init?.method === 'POST') {
        const previewBody = JSON.parse(String(init.body))
        const jobBase = {
          id: 'preview-job-1',
          scan_config_id: null,
          status: 'completed',
          error_message: null,
          created_at: '2026-04-12T00:00:00Z',
          started_at: '2026-04-12T00:00:00Z',
          completed_at: '2026-04-12T00:00:00Z',
        }
        // The slow JSON discovery runs as a separate job: it returns only the
        // discovered json_columns. The fast preview lists JSON columns with no
        // paths until discovery runs.
        if (previewBody.include_json_paths) {
          return mockJsonResponse({
            ...jobBase,
            result_summary: {
              json_columns: [
                {
                  column: 'payload',
                  paths: [
                    { full_path: 'payload.extra.key', path: 'extra.key', sample_values: ['TASK-123'] },
                    { full_path: 'payload.locale', path: 'locale', sample_values: ['en'] },
                  ],
                },
              ],
            },
          })
        }
        return mockJsonResponse({
          ...jobBase,
          result_summary: {
            columns: [
              { name: 'event_name', type_name: 'String', is_nullable: false },
              { name: 'screen', type_name: 'String', is_nullable: false },
              { name: 'created_at', type_name: 'DateTime', is_nullable: false },
              { name: 'payload', type_name: 'JSON', is_nullable: true },
            ],
            rows: [
              {
                event_name: 'purchase',
                screen: 'checkout',
                created_at: '2026-04-12T10:30:00',
                payload: { extra: { key: 'TASK-123' }, locale: 'en' },
              },
            ],
            json_columns: [{ column: 'payload', paths: [] }],
          },
        })
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        postBodies.push(body)
        return mockJsonResponse({
          id: 'scan-1',
          data_source_id: body.data_source_id,
          project_id: 'project-1',
          event_type_id: body.event_type_id,
          name: body.name,
          base_query: body.base_query,
          event_type_column: body.event_type_column,
          time_column: body.time_column,
          event_name_format: body.event_name_format,
          json_value_paths: body.json_value_paths,
          event_group_rules: body.event_group_rules,
          metric_breakdown_columns: body.metric_breakdown_columns,
          metric_breakdown_values_limit: body.metric_breakdown_values_limit,
          distribution_drift_fields: body.distribution_drift_fields,
          app_version_column: body.app_version_column,
          app_version_keep_releases: body.app_version_keep_releases,
          cardinality_threshold: body.cardinality_threshold,
          interval: body.interval,
          replay_chunk_interval: body.replay_chunk_interval,
          scan_lookback_hours: body.scan_lookback_hours,
          scan_row_limit: body.scan_row_limit,
          metrics_row_limit: body.metrics_row_limit,
          created_at: '2026-04-12T00:00:00Z',
          updated_at: '2026-04-12T00:00:00Z',
        })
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
        <AuthContext.Provider value={ownerAuthValue()}>
          <MemoryRouter initialEntries={['/p/demo/scans']}>
            <Routes>
              <Route path="/p/:slug/scans/:scanId" element={<ProjectScansPage />} />
              <Route path="/p/:slug/scans" element={<ProjectScansPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    // A project with no scans shows ONE empty state, and its "New scan" is the
    // way in (#247): the header button only renders while the list is
    // still loading, so a reference to it goes stale once the list answers.
    await clickFirstScanNewScan()

    // Create flow is an in-place page (no dialog). Scoped to the heading here
    // and at the three sibling call sites below: the list's own "New scan"
    // BUTTON carries the same words, so `findByText('New scan')` resolves
    // against the still-mounted list and passes even if the create page never
    // opens. Same reasoning as ScansTab.test.tsx.
    await screen.findByRole('heading', { name: 'New scan' })
    const textboxes = screen.getAllByRole('textbox')
    fireEvent.change(at(textboxes, 0), { target: { value: 'Main scan' } })
    fireEvent.change(at(textboxes, 1), { target: { value: 'SELECT * FROM analytics.events' } })

    const selects = screen.getAllByRole('combobox')
    fireEvent.change(at(selects, 0), { target: { value: 'ds-1' } })

    fireEvent.click(screen.getByRole('button', { name: 'Load preview' }))
    expect(await screen.findByRole('button', { name: 'Reload preview' })).toBeInTheDocument()

    // Every scan must say where its event names come from, in both modes, so
    // this one names the column it reads them from.
    fireEvent.change(screen.getByLabelText('Event name column'), { target: { value: 'screen' } })
    // Catalog + monitoring is the default, and it will not create a scan until
    // both of the columns the dispatcher reads are answered.
    fireEvent.change(screen.getByLabelText('Time column'), { target: { value: 'created_at' } })
    fireEvent.change(screen.getByLabelText('Schedule'), { target: { value: '1h' } })

    fireEvent.click(screen.getByRole('button', { name: 'Advanced' }))
    fireEvent.click(screen.getByRole('button', { name: /Event names and grouping/ }))
    // JSON keys are discovered on demand via a separate job, not by the fast preview.
    fireEvent.click(screen.getByRole('button', { name: 'Discover JSON keys' }))
    fireEvent.click(await screen.findByText('extra.key'))
    fireEvent.click(screen.getByRole('button', { name: 'Add group rule' }))
    fireEvent.change(screen.getByPlaceholderText('e.g. button events'), {
      target: { value: 'product pages' },
    })
    fireEvent.change(screen.getByPlaceholderText('e.g. ^button:'), {
      target: { value: '^product:' },
    })

    fireEvent.click(screen.getByRole('button', { name: /Metric breakdowns and drift/ }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Breakdown by event_name' }))
    fireEvent.change(screen.getByPlaceholderText('Unlimited'), { target: { value: '2' } })

    fireEvent.click(screen.getByRole('button', { name: 'Create scan' }))

    await waitFor(() => {
      expect(postBodies).toContainEqual({
        data_source_id: 'ds-1',
        name: 'Main scan',
        base_query: 'SELECT * FROM analytics.events',
        setup_preset: 'custom',
        event_name_column: null,
        properties_column: null,
        json_string_columns: [],
        event_type_id: null,
        event_type_column: 'screen',
        time_column: 'created_at',
        event_name_format: null,
        json_value_paths: ['payload.extra.key'],
        event_group_rules: [
          {
            name: 'product pages',
            condition_logic: 'all',
            conditions: [{ field: 'event_name', pattern: '^product:' }],
          },
        ],
        metric_breakdown_columns: ['event_name'],
        metric_breakdown_values_limit: 2,
        distribution_drift_fields: [],
        app_version_column: null,
        app_version_prerelease_pattern: null,
        app_version_active_share_min: null,
        platform_column: null,
        cardinality_threshold: 100,
        interval: '1h',
        replay_chunk_interval: null,
        scan_lookback_hours: 24,
        scan_row_limit: null,
        metrics_row_limit: null,
        auto_create_events: true,
      })
    })
  })

  it('creates scan configs with app version observation fields', async () => {
    const postBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/preview') && init?.method === 'POST') {
        return mockJsonResponse({
          id: 'preview-job-1',
          scan_config_id: null,
          status: 'completed',
          error_message: null,
          created_at: '2026-04-12T00:00:00Z',
          started_at: '2026-04-12T00:00:00Z',
          completed_at: '2026-04-12T00:00:00Z',
          result_summary: {
            columns: [
              { name: 'event_name', type_name: 'String', is_nullable: false },
              { name: 'created_at', type_name: 'DateTime', is_nullable: false },
              { name: 'app_version', type_name: 'String', is_nullable: true },
              { name: 'payload', type_name: 'JSON', is_nullable: true },
            ],
            rows: [
              {
                event_name: 'purchase',
                created_at: '2026-04-12T10:30:00',
                app_version: '2.10.0',
                payload: { locale: 'en' },
              },
            ],
            json_columns: [],
          },
        })
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        postBodies.push(body)
        return mockJsonResponse({
          id: 'scan-1',
          data_source_id: body.data_source_id,
          project_id: 'project-1',
          event_type_id: body.event_type_id,
          name: body.name,
          base_query: body.base_query,
          event_type_column: body.event_type_column,
          time_column: body.time_column,
          event_name_format: body.event_name_format,
          json_value_paths: body.json_value_paths,
          event_group_rules: body.event_group_rules,
          metric_breakdown_columns: body.metric_breakdown_columns,
          metric_breakdown_values_limit: body.metric_breakdown_values_limit,
          distribution_drift_fields: body.distribution_drift_fields,
          app_version_column: body.app_version_column,
          app_version_keep_releases: body.app_version_keep_releases,
          cardinality_threshold: body.cardinality_threshold,
          interval: body.interval,
          replay_chunk_interval: body.replay_chunk_interval,
          scan_lookback_hours: body.scan_lookback_hours,
          scan_row_limit: body.scan_row_limit,
          metrics_row_limit: body.metrics_row_limit,
          created_at: '2026-04-12T00:00:00Z',
          updated_at: '2026-04-12T00:00:00Z',
        })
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
        <AuthContext.Provider value={ownerAuthValue()}>
          <MemoryRouter initialEntries={['/p/demo/scans']}>
            <Routes>
              <Route path="/p/:slug/scans/:scanId" element={<ProjectScansPage />} />
              <Route path="/p/:slug/scans" element={<ProjectScansPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await clickFirstScanNewScan()

    await screen.findByRole('heading', { name: 'New scan' })
    const textboxes = screen.getAllByRole('textbox')
    fireEvent.change(at(textboxes, 0), { target: { value: 'Versioned scan' } })
    fireEvent.change(at(textboxes, 1), { target: { value: 'SELECT * FROM analytics.events' } })
    fireEvent.change(at(screen.getAllByRole('combobox'), 0), { target: { value: 'ds-1' } })

    fireEvent.click(screen.getByRole('button', { name: 'Load preview' }))
    await screen.findByTestId('scan-preview-panel')

    // Catalog-only scans still have to say where their event names come from.
    fireEvent.change(screen.getByLabelText('Event name column'), { target: { value: 'event_name' } })

    // App version is orthogonal to monitoring, so this scan is catalog-only —
    // which is exactly the mode where leaving the schedule empty is legitimate.
    fireEvent.click(screen.getByRole('radio', { name: 'Catalog only' }))
    fireEvent.click(screen.getByRole('button', { name: 'Advanced' }))
    fireEvent.click(screen.getByRole('button', { name: /App version/ }))
    fireEvent.change(screen.getByLabelText('App version column'), {
      target: { value: 'app_version' },
    })
    expect(screen.queryByLabelText('Releases to keep')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Create scan' }))

    await waitFor(() => {
      expect(postBodies).toContainEqual(
        expect.objectContaining({
          name: 'Versioned scan',
          app_version_column: 'app_version',
        }),
      )
      expect(postBodies[0]).not.toHaveProperty('app_version_keep_releases')
    })
  })
})
