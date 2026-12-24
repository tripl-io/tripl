import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { vi } from 'vitest'
import { ActiveProjectContext } from '@/components/active-project-context'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import MonitoringDetailPage from '@/pages/MonitoringDetailPage'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import { SessionProject } from '@/test/PersonaProject'
import type { EventMetricPoint, Project } from '@/types'

export const MONITORING_AMBIENT_GETS = [
  'auth-status', 'dependencies', 'distribution-drifts', 'docs-backlinks',
  'event-type-owners', 'implementation-tickets', 'members', 'planned-events',
  'variable-drifts', 'property-drifts', 'properties', 'seasonality',
  'top-movers', 'subscriptions',
] as const

/** The page writes its view state to the URL; this reads it back. */
export function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-search">{location.search}</output>
}

export function errorResponse(status = 500) {
  return new Response(JSON.stringify({ detail: 'boom' }), { status, headers: { 'Content-Type': 'application/json' } })
}

export function mockJsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

export function metricPoint(bucket: string, count: number): EventMetricPoint {
  return {
    bucket, count, expected_count: null, stddev: null,
    is_anomaly: false, anomaly_direction: null, z_score: null,
  }
}

export function matchMonitoringAmbient(input: RequestInfo | URL, init?: RequestInit): Response | null {
  const url = String(input)
  if (url.includes('/api/v1/projects/demo/events/event-1/properties')) return mockJsonResponse([])
  if (url.includes('/api/v1/projects/demo/events/event-1/health')) {
    return new Response(JSON.stringify({ detail: 'Not found' }), {
      status: 404, headers: { 'Content-Type': 'application/json' },
    })
  }
  return matchAmbientGet(input, MONITORING_AMBIENT_GETS, init)
}

/** `project` is the shell's answer, as ActiveProjectContext hands it down. */
export function renderMonitoringPage(search = '', project?: Project) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ActiveProjectContext.Provider value={project}>
        <MemoryRouter initialEntries={[`/p/demo/monitoring/project-total/scan-1${search}`]}>
          <Routes>
            <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
          </Routes>
          <LocationProbe />
        </MemoryRouter>
      </ActiveProjectContext.Provider>
    </QueryClientProvider>,
  )
  return { ...view, queryClient }
}

export function eventTypeFixture() {
  return {
    id: 'type-1',
    project_id: 'project-1',
    name: 'page',
    display_name: 'Page',
    description: '',
    color: '#0ea5e9',
    order: 0,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    field_definitions: [
      {
        id: 'field-country',
        event_type_id: 'type-1',
        name: 'country',
        display_name: 'Country',
        field_type: 'string',
        is_required: true,
        enum_options: null,
        description: '',
        order: 0,
        sensitivity: 'pii',
      },
    ],
  }
}

export function eventFixture() {
  return {
    id: 'event-1',
    project_id: 'project-1',
    event_type_id: 'type-1',
    event_type: { id: 'type-1', name: 'page', display_name: 'Page', color: '#0ea5e9' },
    name: 'checkout_completed',
    // The API always sends the key; equal to the name here, which is the case
    // where the Details card deliberately shows no separate row.
    source_name: 'checkout_completed',
    description: 'Fired on checkout.',
    order: 0,
    status: 'live',
    sunset_at: null,
    last_seen_at: '2026-01-02T00:00:00Z',
    metric_breakdown_columns: ['platform'],
    drift_count: 2,
    tags: [{ id: 'tag-1', name: 'revenue' }],
    field_values: [
      { id: 'fv-1', field_definition_id: 'field-country', value: 'US', variable_values: [] },
    ],
    meta_values: [],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-02T00:00:00Z',
  }
}

export function renderEventDetail(search = '') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/p/demo/monitoring/event/event-1${search}`]}>
        <Routes>
          <Route path="/p/:slug/monitoring/:scope/:id" element={<MonitoringDetailPage />} />
          <Route path="/p/:slug/events/:tab/:eventId/edit" element={<div>edit-page</div>} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { ...view, queryClient }
}

export interface EventDetailFetchOpts {
  metricsData?: EventMetricPoint[]
  event?: Record<string, unknown>
  breakdowns?: Record<string, unknown>
  latestSignal?: Record<string, unknown> | null
  tickets?: Record<string, unknown>[]
  /** The event `superseded_by_event_id` points at. `null` answers 404, the
   *  same as a successor the reader cannot see. */
  successor?: Record<string, unknown> | null
  /** GET /events/event-1/migration; absent answers 404 (#258). */
  migration?: Record<string, unknown>
  /** GET /events/event-1/history; defaults to no entries. */
  history?: Record<string, unknown>[]
  /** GET /event-type-owners, the project's event-type owners; defaults to none. */
  typeOwners?: Record<string, unknown>[]
  sigmaThreshold?: number
}

export function installEventDetailFetch(opts: EventDetailFetchOpts = {}) {
  const metricsData = opts.metricsData ?? [metricPoint('2026-01-02T00:00:00Z', 200)]
  const latestSignal = opts.latestSignal ?? null
  const event = opts.event ?? eventFixture()
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([eventTypeFixture()])
    if (url.endsWith('/api/v1/projects/demo/meta-fields')) return mockJsonResponse([])
    if (url.endsWith('/api/v1/projects/demo/properties')) return mockJsonResponse([])
    // The properties grid's variable list, for the field values' tokens.
    if (url.includes('/api/v1/projects/demo/properties?')) return mockJsonResponse({ items: [], total: 0 })
    if (url.includes('/api/v1/projects/demo/events/event-1/history')) return mockJsonResponse(opts.history ?? [])
    if (url.includes('/api/v1/projects/demo/events/event-1/metrics/breakdowns')) {
      return mockJsonResponse(opts.breakdowns ?? {
        event_id: 'event-1', scan_config_id: 'scan-1', interval: '1h',
        columns: [], selected_column: null, series: [],
      })
    }
    if (url.includes('/api/v1/projects/demo/events/event-1/metrics')) {
      return mockJsonResponse({
        scope: 'event', scan_config_id: 'scan-1', event_id: 'event-1', event_type_id: 'type-1',
        interval: '1h', latest_signal: latestSignal, data: metricsData, forecast: [],
        ...(opts.sigmaThreshold === undefined ? {} : { sigma_threshold: opts.sigmaThreshold }),
      })
    }
    if (url.includes('/api/v1/projects/demo/events/event-1/photos')) return mockJsonResponse([])
    if (url.includes('/api/v1/projects/demo/events/event-1/comments')) return mockJsonResponse([])
    if (url.includes('/api/v1/users?')) return mockJsonResponse([])
    if (url.endsWith('/api/v1/projects/demo/event-type-owners')) return mockJsonResponse(opts.typeOwners ?? [])
    if (url.endsWith('/api/v1/settings/photo-limits')) return mockJsonResponse({ photo_max_size_mb: 10 })
    if (url.includes('/api/v1/projects/demo/events/event-1/migration')) {
      return opts.migration
        ? mockJsonResponse(opts.migration)
        : new Response('{}', { status: 404, headers: { 'Content-Type': 'application/json' } })
    }
    if (url.includes('/api/v1/projects/demo/events/event-1/implementation-tickets')) {
      return mockJsonResponse(opts.tickets ?? [])
    }
    if (url.endsWith('/api/v1/projects/demo/events/event-1')) return mockJsonResponse(event)
    if (url.endsWith('/api/v1/projects/demo/events/event-2')) {
      return opts.successor
        ? mockJsonResponse(opts.successor)
        : new Response('{}', { status: 404, headers: { 'Content-Type': 'application/json' } })
    }
    if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) {
      return mockJsonResponse({ id: 'scan-1', app_version_column: null })
    }
    if (url.includes('/api/v1/projects/demo/annotations')) return mockJsonResponse([])
    const ambient = matchMonitoringAmbient(input, init)
    if (ambient) return ambient
    throw recordUnhandledFetch(url)
  })
}

// A drop that bottomed out at zero: the detector clamps such z-scores to a
// constant magnitude (here -20), so the banner must read the outcome
// ("dropped to zero") rather than the uninformative number.
export function dropToZeroSignal(): Record<string, unknown> {
  return {
    scan_config_id: 'scan-1',
    scope_type: 'event',
    scope_ref: 'event-1',
    state: 'recent',
    event_id: 'event-1',
    event_type_id: null,
    bucket: '2026-01-02T00:00:00Z',
    actual_count: 0,
    expected_count: 120,
    stddev: 6,
    z_score: -20,
    direction: 'drop',
  }
}

export function metricSeriesPoint(bucket: string, value: number) {
  return {
    bucket, value, expected_count: null, stddev: null,
    is_anomaly: false, anomaly_direction: null, z_score: null,
  }
}

function metricDefinitionBase(interval: string | null) {
  return {
    id: 'metric-1', project_id: 'p-1', name: 'dau', display_name: 'Daily Active Users',
    description: '', color: '#8884d8', order: 0, unit: null, status: 'active',
    owner_id: null, reviewed: false, kind: 'sql', aggregation: null, composition: null,
    config: {}, breakdown_columns: [], breakdown_values_limit: null, app_version_column: null,
    platform_column: null, data_source_id: null, interval, replay_chunk_interval: null,
    numerator_event_id: null, numerator_event_type_id: null,
    denominator_event_id: null, denominator_event_type_id: null,
    anomaly_detection_enabled: true, last_collected_at: null,
    last_collection_status: null, last_collection_error: null,
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  }
}

export function metricDefinitionResponse(
  interval: string | null,
  overrides: Record<string, unknown> = {},
) {
  return { ...metricDefinitionBase(interval), ...overrides }
}

export function metricAnnotationFixture(overrides: Record<string, unknown> = {}) {
  return {
    id: 'ann-1', project_id: 'p-1', scope_type: 'metric', scope_ref: 'metric-1',
    bucket: '2026-01-02T00:00:00Z', label: 'v2.0 release', description: null,
    color: '#ef4444', source: 'manual', url: null, created_by_user_id: null,
    created_at: '2026-01-01T00:00:00Z', ...overrides,
  }
}

export function installMetricDetailFetch(
  interval: string,
  definitionOverrides: Record<string, unknown> = {},
  seriesOverrides: Record<string, unknown> = {},
  annotations: Array<Record<string, unknown>> = [],
  breakdownsOverrides: Record<string, unknown> = {},
  versionsOverrides: Record<string, unknown> = {},
  settledCollectionStatus: 'success' | 'error' | null = null,
) {
  let collectStarted = false
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
    // The Definition card resolves each referenced event by id.
    if (url.endsWith('/api/v1/projects/demo/events/event-a')) {
      return mockJsonResponse({ id: 'event-a', name: 'checkout_completed' })
    }
    if (url.endsWith('/api/v1/projects/demo/events/event-b')) {
      return mockJsonResponse({ id: 'event-b', name: 'session_started' })
    }
    if (url.endsWith('/api/v1/projects/demo/fact-tables')) {
      return mockJsonResponse({
        items: [{
          id: 'ft-1', project_id: 'p-1', name: 'orders', display_name: 'Orders',
          description: '', color: '#6366f1', order: 0, data_source_id: null,
          timestamp_column: 'created_at',
          created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
        }],
        total: 1,
      })
    }
    if (url.endsWith('/api/v1/projects/demo/fact-tables/ft-1')) {
      return mockJsonResponse({
        id: 'ft-1', project_id: 'p-1', name: 'orders', display_name: 'Orders',
        description: '', color: '#6366f1', order: 0, data_source_id: null,
        timestamp_column: 'created_at', sql: 'SELECT * FROM orders',
        columns: [{ name: 'created_at', type: 'timestamp' }],
        identifier_columns: [], row_filters: [],
        created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
      })
    }
    if (url.includes('/api/v1/projects/demo/metrics/metric-1/series')) {
      return mockJsonResponse({
        metric_id: 'metric-1', scan_config_id: null, interval, latest_signal: null,
        // Two same-day points: they collapse into one daily bucket only when
        // the effective granularity is 'day'.
        data: [
          metricSeriesPoint('2026-01-02T05:00:00Z', 10),
          metricSeriesPoint('2026-01-02T18:00:00Z', 20),
        ],
        ...seriesOverrides,
      })
    }
    if (url.includes('/api/v1/projects/demo/metrics/metric-1/breakdowns')) {
      return mockJsonResponse({
        metric_id: 'metric-1', scan_config_id: null, interval,
        columns: [], selected_column: null, series: [], ...breakdownsOverrides,
      })
    }
    if (url.includes('/api/v1/projects/demo/metrics/metric-1/versions')) {
      return mockJsonResponse({
        metric_id: 'metric-1', scan_config_id: null, app_version_column: 'app_version',
        interval, latest_version: '2.0.0',
        versions: [{ version: '2.0.0', is_other: false, is_latest: true, is_active: true }],
        series: [{
          version: '2.0.0', is_other: false, is_latest: true, is_active: true, total_value: 0.3,
          data: [
            metricSeriesPoint('2026-01-01T00:00:00Z', 0.1),
            metricSeriesPoint('2026-01-02T00:00:00Z', 0.2),
          ],
        }],
        ...versionsOverrides,
      })
    }
    // Manual "Collect now" — the POST the scenario's collect step hangs on.
    if (url.endsWith('/api/v1/projects/demo/metrics/metric-1/collect')) {
      collectStarted = true
      return mockJsonResponse({
        metric_id: 'metric-1', status: 'queued', window_from: null, window_to: null,
        task_id: 'task-1',
        // The batch is capped, so a click reports the size it actually got.
        metric_count: 3,
      })
    }
    if (url.endsWith('/api/v1/projects/demo/metrics/metric-1')) {
      return mockJsonResponse(metricDefinitionResponse(interval, {
        ...definitionOverrides,
        ...(collectStarted && settledCollectionStatus
          ? { last_collection_status: settledCollectionStatus }
          : {}),
      }))
    }
    if (url.includes('/api/v1/projects/demo/annotations')) {
      if (init?.method === 'POST') {
        const posted = JSON.parse(String(init.body)) as Record<string, unknown>
        return new Response(JSON.stringify(metricAnnotationFixture(posted)), {
          status: 201, headers: { 'Content-Type': 'application/json' },
        })
      }
      return mockJsonResponse(annotations)
    }
    const ambient = matchMonitoringAmbient(input, init)
    if (ambient) return ambient
    throw recordUnhandledFetch(url)
  })
}

export function renderMetricDetail(auth: AuthContextValue | null = null) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const result = render(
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
    </QueryClientProvider>,
  )
  return { ...result, queryClient }
}
