import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import ProjectScansPage from './ProjectScansPage'
import { at } from '@/test/at'
import { pickDate } from '@/test/pickers'
import { recordUnhandledFetch } from '@/test/fetchGuard'
import {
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

describe('ProjectSettingsPage — scans', () => {
  it('shows added signals in scan job results', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([
          {
            id: 'type-1',
            project_id: 'project-1',
            name: 'page',
            display_name: 'Page',
            description: '',
            color: '#0ea5e9',
            order: 0,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            field_definitions: [],
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans')) {
        return mockJsonResponse([
          {
            id: 'scan-1',
            data_source_id: 'ds-1',
            project_id: 'project-1',
            event_type_id: 'type-1',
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
            replay_chunk_interval: null,
            scan_lookback_hours: null,
            scan_row_limit: null,
            metrics_row_limit: null,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/scan-1/jobs')) {
        return mockJsonResponse([
          {
            id: 'job-1',
            scan_config_id: 'scan-1',
            status: 'completed',
            started_at: '2026-01-01T00:00:00Z',
            completed_at: '2026-01-01T00:01:00Z',
            result_summary: {
              events_created: 1,
              variables_created: 0,
              events_skipped: 0,
              columns_analyzed: 2,
              signals_added: 2,
              alerts_queued: 1,
              details: [],
            },
            error_message: null,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:01:00Z',
          },
        ])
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

    fireEvent.click(await screen.findByText('Main scan'))

    // Job result details (signals / alerts) live in the expandable job row.
    const startedCell = await screen.findByText('Started')
    const jobsTable = startedCell.closest('table')!
    const expandButton = at(within(jobsTable).getAllByRole('button'), -1)
    fireEvent.click(expandButton)

    // The run leads with what it did; the raw counters sit behind a disclosure.
    // This case is about the counters, so open them.
    fireEvent.click(await screen.findByRole('button', { name: 'Show raw counters' }))

    expect(await screen.findByText('Signals added')).toBeInTheDocument()
    expect(screen.getByText('Alerts queued')).toBeInTheDocument()
  })

  it('applies saved scan group rules to existing events', async () => {
    const calls: string[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      calls.push(`${init?.method ?? 'GET'} ${url}`)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([
          {
            id: 'type-1',
            project_id: 'project-1',
            name: 'page',
            display_name: 'Page',
            description: '',
            color: '#0ea5e9',
            order: 0,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            field_definitions: [],
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse([
          {
            id: 'scan-1',
            data_source_id: 'ds-1',
            project_id: 'project-1',
            event_type_id: 'type-1',
            name: 'Main scan',
            base_query: 'SELECT * FROM analytics.events',
            event_type_column: null,
            time_column: null,
            event_name_format: null,
            json_value_paths: [],
            event_group_rules: [
              {
                name: 'button events',
                condition_logic: 'all',
                conditions: [{ field: 'event_name', pattern: '^button:' }],
              },
            ],
            metric_breakdown_columns: [],
            metric_breakdown_values_limit: null,
            distribution_drift_fields: [],
            cardinality_threshold: 100,
            interval: null,
            replay_chunk_interval: null,
            scan_lookback_hours: null,
            scan_row_limit: null,
            metrics_row_limit: null,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/scan-1/jobs')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/scan-1/event-groups/apply') && init?.method === 'POST') {
        return mockJsonResponse({
          id: 'job-apply-1',
          scan_config_id: 'scan-1',
          status: 'pending',
          started_at: null,
          completed_at: null,
          result_summary: null,
          error_message: null,
          created_at: '2026-01-01T00:00:00Z',
          updated_at: '2026-01-01T00:00:00Z',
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

    fireEvent.click(await screen.findByText('Main scan'))
    // On the Event mapping "Event group rules" row (#247).
    fireEvent.click(await screen.findByRole('button', { name: /Apply to existing events/ }))

    expect(await screen.findByText('Group apply queued.')).toBeInTheDocument()
    expect(calls).toContain('POST /api/v1/projects/demo/scans/scan-1/event-groups/apply')
  })

  it('starts metrics replay for a selected scan period', async () => {
    const replayBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([
          {
            id: 'type-1',
            project_id: 'project-1',
            name: 'page',
            display_name: 'Page',
            description: '',
            color: '#0ea5e9',
            order: 0,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            field_definitions: [],
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse([
          {
            id: 'scan-1',
            data_source_id: 'ds-1',
            project_id: 'project-1',
            event_type_id: 'type-1',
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
            replay_chunk_interval: null,
            scan_lookback_hours: null,
            scan_row_limit: null,
            metrics_row_limit: null,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/scan-1/jobs')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/scan-1/metrics/replay') && init?.method === 'POST') {
        replayBodies.push(JSON.parse(String(init.body)))
        return mockJsonResponse({
          id: 'job-2',
          scan_config_id: 'scan-1',
          status: 'pending',
          started_at: null,
          completed_at: null,
          result_summary: null,
          error_message: null,
          created_at: '2026-01-01T00:00:00Z',
          updated_at: '2026-01-01T00:00:00Z',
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

    fireEvent.click(await screen.findByText('Main scan'))
    // Replay lives in the scan page header, not the danger zone (#247).
    fireEvent.click(await screen.findByRole('button', { name: /Replay a period/ }))

    // The app's date-time pickers, picked the way a user does. Days of the
    // month they open on: jsdom closes a popover nested in a Dialog when its
    // month buttons are clicked (a real browser does not).
    const now = new Date()
    const day = (n: number) =>
      `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(n).padStart(2, '0')}`
    await pickDate('From', day(1), '00:00')
    await pickDate('To', day(2), '00:00')

    fireEvent.click(screen.getByRole('button', { name: /Replay period/i }))

    await waitFor(() => {
      expect(replayBodies).toEqual([
        {
          time_from: new Date(`${day(1)}T00:00`).toISOString(),
          time_to: new Date(`${day(2)}T00:00`).toISOString(),
        },
      ])
    })
  })

  it('keeps saved JSON value paths visible when edit preview omits them', async () => {
    const previewBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans') && (!init || !init.method || init.method === 'GET')) {
        return mockJsonResponse([
          {
            id: 'scan-1',
            data_source_id: 'ds-1',
            project_id: 'project-1',
            event_type_id: null,
            name: 'Main scan',
            base_query: 'SELECT * FROM analytics.events',
            event_type_column: null,
            time_column: null,
            event_name_format: null,
            json_value_paths: ['payload.extra.key'],
            event_group_rules: [],
            metric_breakdown_columns: [],
            metric_breakdown_values_limit: null,
            distribution_drift_fields: [],
            cardinality_threshold: 100,
            interval: null,
            replay_chunk_interval: null,
            scan_lookback_hours: null,
            scan_row_limit: null,
            metrics_row_limit: null,
            created_at: '2026-04-12T00:00:00Z',
            updated_at: '2026-04-12T00:00:00Z',
          },
        ])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/scan-1/jobs')) {
        return mockJsonResponse([])
      }

      if (url.endsWith('/api/v1/projects/demo/scans/preview') && init?.method === 'POST') {
        const previewBody = JSON.parse(String(init.body))
        previewBodies.push(previewBody)
        const jobBase = {
          id: 'preview-job-1',
          scan_config_id: null,
          status: 'completed',
          error_message: null,
          created_at: '2026-04-12T00:00:00Z',
          started_at: '2026-04-12T00:00:00Z',
          completed_at: '2026-04-12T00:00:00Z',
        }
        if (previewBody.include_json_paths) {
          return mockJsonResponse({
            ...jobBase,
            result_summary: {
              json_columns: [
                {
                  column: 'payload',
                  paths: [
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
              { name: 'payload', type_name: 'JSON', is_nullable: true },
            ],
            rows: [
              {
                event_name: 'purchase',
                payload: { locale: 'en' },
              },
            ],
            json_columns: [{ column: 'payload', paths: [] }],
          },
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

    // Edit now lives on the scan detail page's Configuration tab (no dialog).
    fireEvent.click(await screen.findByText('Main scan'))
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }))

    fireEvent.click(await screen.findByRole('button', { name: 'Load preview' }))

    // The saved json_value_paths stay visible immediately after the fast
    // preview, before any JSON key discovery runs.
    expect(await screen.findByText('extra.key')).toBeInTheDocument()

    // Discovering JSON keys is a separate job that carries the selected paths.
    fireEvent.click(screen.getByRole('button', { name: 'Discover JSON keys' }))

    await waitFor(() => {
      expect(previewBodies).toContainEqual({
        data_source_id: 'ds-1',
        base_query: 'SELECT * FROM analytics.events',
        json_value_paths: ['payload.extra.key'],
        time_column: null,
        scan_lookback_hours: null,
        json_string_columns: [],
        include_json_paths: true,
      })
    })

    expect(await screen.findByText('locale')).toBeInTheDocument()
    expect(screen.getByText('extra.key')).toBeInTheDocument()
  })
})
