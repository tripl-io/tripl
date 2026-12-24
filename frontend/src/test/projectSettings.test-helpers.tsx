import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Route } from 'react-router-dom'
import { expect } from 'vitest'
import type { AuthContextValue } from '@/components/auth-context'
import { PROJECT_SURFACES_MOVED_FROM_SETTINGS } from '@/lib/navigation'
import ProjectSettingsPage from '@/pages/ProjectSettingsPage'
import { matchAmbientGet } from '@/test/fetchGuard'

export function mockJsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

export function ownerAuthValue(): AuthContextValue {
  return {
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
}

/**
 * Open the create page from the empty Scans page's first-scan state, and wait
 * for its SQL editor: it is a lazy chunk, so the form's heading renders before
 * the editor's textbox does.
 */
export async function clickFirstScanNewScan() {
  const emptyState = (await screen.findByRole('heading', { name: 'Create your first scan' }))
    .closest('[data-slot="empty-state"]') as HTMLElement
  fireEvent.click(within(emptyState).getByRole('button', { name: 'New scan' }))
  await waitFor(() => expect(screen.queryByText('Loading editor…')).toBeNull())
}

/**
 * The routes App.tsx mounts this page on: every project
 * surface at `/p/:slug/<surface>[/:itemId]` (#238), then the
 * `/settings/:tab` family that keeps detection and redirects the rest.
 */
export function projectSettingsRoutes() {
  return [
    ...PROJECT_SURFACES_MOVED_FROM_SETTINGS.flatMap((surface) => [
      <Route
        key={`${surface}-item`}
        path={`/p/:slug/${surface}/:itemId`}
        element={<ProjectSettingsPage surface={surface} />}
      />,
      <Route
        key={surface}
        path={`/p/:slug/${surface}`}
        element={<ProjectSettingsPage surface={surface} />}
      />,
    ]),
    <Route key="tab-item" path="/p/:slug/settings/:tab/:itemId" element={<ProjectSettingsPage />} />,
    <Route key="tab" path="/p/:slug/settings/:tab" element={<ProjectSettingsPage />} />,
    <Route key="index" path="/p/:slug/settings" element={<ProjectSettingsPage />} />,
  ]
}

export function matchScanSourceGet(url: string): Response | null {
  if (url.includes('/data-sources/') && url.includes('/schema')) {
    return mockJsonResponse({
      tables: [
        { name: 'events', columns: [{ name: 'id', data_type: 'UInt64' }] },
      ],
    })
  }

  if (url.endsWith('/api/v1/data-sources')) {
    return mockJsonResponse([
      {
        id: 'ds-1',
        name: 'Main DS',
        db_type: 'clickhouse',
        host: 'localhost',
        port: 8123,
        database_name: 'default',
        username: 'default',
        password_set: false,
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
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      },
    ])
  }

  return null
}

const AMBIENT_KEYS = [
  'alert-inbox',
  'anomalies-signals',
  'anomaly-settings',
  'anomaly-holiday-countries',
  'anomaly-scope-overrides',
  'scans-activity',
  'row-limits',
] as const

export function matchProjectFallbackFetch(
  input: string | URL | Request,
  init?: RequestInit,
): Response | null {
  const url = String(input)
  if (/\/api\/v1\/projects\/(demo|other)$/.test(url)) {
    const slug = url.endsWith('/other') ? 'other' : 'demo'
    return mockJsonResponse({
      id: slug === 'other' ? 'project-2' : 'project-1',
      name: slug,
      slug,
      description: '',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    })
  }
  if (url.endsWith('/api/v1/projects/demo/scans/scan-1')) {
    return mockJsonResponse({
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
      auto_create_events: true,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    })
  }
  if (url.includes('/api/v1/projects/demo/scans/scan-1/jobs?')) return mockJsonResponse([])
  return matchAmbientGet(input, AMBIENT_KEYS, init)
}
