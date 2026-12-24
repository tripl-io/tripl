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

describe('ProjectSettingsPage — scan dry-run agreement', () => {
  // Three components, one screen, one answer. The dry-run panel, the unmapped
  // column list inside it and the "Create N fields" offer under it used to be
  // computed from two different reserved-column sets and printed contradicting
  // claims about the same data: "No new fields — every column is already mapped"
  // directly above "Unmapped columns: created_at, payload" and a button offering
  // to create those very fields.
  it('offers to create exactly the columns the dry run says a run would skip', async () => {
    const bulkBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([
          {
            id: 'type-1',
            project_id: 'project-1',
            name: 'purchase',
            display_name: 'Purchase',
            description: '',
            color: '#0ea5e9',
            order: 0,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            field_definitions: [
              {
                id: 'field-1',
                event_type_id: 'type-1',
                name: 'event_name',
                display_name: 'Event name',
                field_type: 'string',
                is_required: false,
                enum_options: null,
                description: '',
                order: 0,
                sensitivity: 'none',
              },
            ],
          },
        ])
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
              { name: 'payload', type_name: 'JSON', is_nullable: true },
            ],
            rows: [
              {
                event_name: 'purchase',
                created_at: '2026-04-12T10:30:00',
                payload: { total: 42 },
              },
            ],
            json_columns: [],
          },
        })
      }

      // The authoritative answer: `unmapped_columns` comes out of the backend's
      // full reserved_catalog_columns set, and the button under the panel is
      // driven by it rather than by a second reading of the preview columns.
      if (url.endsWith('/api/v1/projects/demo/scans/dry-run') && init?.method === 'POST') {
        return mockJsonResponse({
          id: 'dry-run-job-1',
          status: 'completed',
          started_at: '2026-04-12T00:00:00Z',
          completed_at: '2026-04-12T00:00:00Z',
          error_message: null,
          created_at: '2026-04-12T00:00:00Z',
          updated_at: '2026-04-12T00:00:00Z',
          result_summary: {
            window_from: null,
            window_to: null,
            sampled_rows: 1,
            sample_row_limit: 5000,
            sample_is_complete: true,
            breakdown_combinations: 1,
            events: [
              {
                name: 'purchase',
                source_name: 'purchase',
                event_type: 'Purchase',
                approx_row_count: 1,
                share_of_sample: 1,
                status: 'new',
                grouped_by_rule: null,
                count_confidence: 'exact',
              },
            ],
            events_truncated: false,
            max_events_reached: false,
            // Empty on the explicit-event-type path, always: a run writes only
            // into the fields "Purchase" already declares.
            fields: [],
            templated_columns: [],
            reserved_columns: [],
            unmapped_columns: ['created_at', 'payload'],
            warnings: [],
            errors: [],
          },
        })
      }

      if (
        url.endsWith('/api/v1/projects/demo/event-types/type-1/fields/bulk')
        && init?.method === 'POST'
      ) {
        bulkBodies.push(JSON.parse(String(init.body)))
        return mockJsonResponse([
          {
            id: 'field-1',
            event_type_id: 'type-1',
            name: 'event_name',
            display_name: 'Event name',
            field_type: 'string',
            is_required: false,
            enum_options: null,
            description: '',
            order: 0,
            sensitivity: 'none',
          },
          {
            id: 'field-2',
            event_type_id: 'type-1',
            name: 'created_at',
            display_name: 'created_at',
            field_type: 'string',
            is_required: false,
            enum_options: null,
            description: '',
            order: 1,
            sensitivity: 'none',
          },
          {
            id: 'field-3',
            event_type_id: 'type-1',
            name: 'payload',
            display_name: 'payload',
            field_type: 'json',
            is_required: false,
            enum_options: null,
            description: '',
            order: 2,
            sensitivity: 'none',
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

    await clickFirstScanNewScan()

    await screen.findByRole('heading', { name: 'New scan' })
    const textboxes = screen.getAllByRole('textbox')
    fireEvent.change(at(textboxes, 0), { target: { value: 'Main scan' } })
    fireEvent.change(at(textboxes, 1), { target: { value: 'SELECT * FROM analytics.events' } })

    const selects = screen.getAllByRole('combobox')
    fireEvent.change(at(selects, 0), { target: { value: 'ds-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Load preview' }))

    await screen.findByTestId('scan-preview-panel')

    const updatedSelects = screen.getAllByRole('combobox')
    fireEvent.change(at(updatedSelects, 1), { target: { value: 'type-1' } })

    // Nothing is asked of the warehouse until the draft can name its events, so
    // the answer is one click away once the event type is picked.
    fireEvent.click(await screen.findByRole('button', { name: 'Show what this scan would create' }))

    // The headline that used to be false on this exact path.
    expect(
      await screen.findByText(
        'No new fields — a run only fills the fields this event type already declares.'
        + ' The columns it does not declare are listed below.',
      ),
    ).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/every column is already mapped/)
    expect(
      screen.getByText(/created_at, payload — no field matches them/),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Create 2 fields' }))

    await waitFor(() => {
      expect(bulkBodies).toContainEqual({
        fields: [
          {
            name: 'created_at',
            display_name: 'created_at',
            field_type: 'string',
          },
          {
            name: 'payload',
            display_name: 'payload',
            field_type: 'json',
          },
        ],
      })
    })
  })

  // The case above cannot tell the two implementations apart: with no app
  // version, platform or time column named, the reserved set the button used to
  // build in TypeScript ({event type column, time column}) and the backend's
  // `reserved_catalog_columns` happen to agree, so both produce "Create 2
  // fields". This one is the case where they DISAGREE, which is the only kind
  // that can catch the defect coming back.
  //
  // The draft names `app_version` as its app version column and `platform` as
  // its platform column. Those are metric dimensions: the backend reserves them
  // and leaves them out of `unmapped_columns`, and the panel says so out loud.
  // The old local recomputation subtracted neither, so it offered "Create 4
  // fields" — app_version and platform included — one line under a panel
  // listing those very columns as reserved. Accepting that offer gives them
  // FieldDefinitions, and `plan_column_meta` then folds them into event
  // identity on every subsequent run.
  //
  // So this asserts the whole screen agrees: whatever the panel calls reserved,
  // the button does not offer, and the request carries only what the dry run
  // called unmapped. It fails if anyone reintroduces a second answer at the
  // call site, which a unit test on the component alone cannot see.
  it('never offers a column the dry run reserved, even though a local reserved set would', async () => {
    const bulkBodies: unknown[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      const source = matchScanSourceGet(url)
      if (source) return source

      if (url.endsWith('/api/v1/projects/demo/event-types')) {
        return mockJsonResponse([
          {
            id: 'type-1',
            project_id: 'project-1',
            name: 'purchase',
            display_name: 'Purchase',
            description: '',
            color: '#0ea5e9',
            order: 0,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            field_definitions: [
              {
                id: 'field-1',
                event_type_id: 'type-1',
                name: 'event_name',
                display_name: 'Event name',
                field_type: 'string',
                is_required: false,
                enum_options: null,
                description: '',
                order: 0,
                sensitivity: 'none',
              },
            ],
          },
        ])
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
              { name: 'platform', type_name: 'String', is_nullable: true },
              { name: 'payload', type_name: 'JSON', is_nullable: true },
            ],
            rows: [
              {
                event_name: 'purchase',
                created_at: '2026-04-12T10:30:00',
                app_version: '2.10.0',
                platform: 'ios',
                payload: { total: 42 },
              },
            ],
            json_columns: [],
          },
        })
      }

      // What `build_dry_run_payload` returns for this draft. The explicit event
      // type makes may_create_fields False, so `fields` is empty; the app
      // version and platform columns land in `reserved_catalog_columns`, so
      // `unmapped_columns` is the rest minus the one field "Purchase" declares.
      if (url.endsWith('/api/v1/projects/demo/scans/dry-run') && init?.method === 'POST') {
        return mockJsonResponse({
          id: 'dry-run-job-1',
          status: 'completed',
          started_at: '2026-04-12T00:00:00Z',
          completed_at: '2026-04-12T00:00:00Z',
          error_message: null,
          created_at: '2026-04-12T00:00:00Z',
          updated_at: '2026-04-12T00:00:00Z',
          result_summary: {
            window_from: null,
            window_to: null,
            sampled_rows: 1,
            sample_row_limit: 5000,
            sample_is_complete: true,
            breakdown_combinations: 1,
            events: [
              {
                name: 'purchase',
                source_name: 'purchase',
                event_type: 'Purchase',
                approx_row_count: 1,
                share_of_sample: 1,
                status: 'new',
                grouped_by_rule: null,
                count_confidence: 'exact',
              },
            ],
            events_truncated: false,
            max_events_reached: false,
            fields: [],
            templated_columns: [],
            reserved_columns: ['app_version', 'platform'],
            unmapped_columns: ['created_at', 'payload'],
            warnings: [],
            errors: [],
          },
        })
      }

      if (
        url.endsWith('/api/v1/projects/demo/event-types/type-1/fields/bulk')
        && init?.method === 'POST'
      ) {
        bulkBodies.push(JSON.parse(String(init.body)))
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

    const selects = screen.getAllByRole('combobox')
    fireEvent.change(at(selects, 0), { target: { value: 'ds-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Load preview' }))

    await screen.findByTestId('scan-preview-panel')

    const updatedSelects = screen.getAllByRole('combobox')
    fireEvent.change(at(updatedSelects, 1), { target: { value: 'type-1' } })

    // Named before the check runs, so the answer the panel renders is the answer
    // for a draft that reserves them — not a stale one the button would hide for.
    fireEvent.click(screen.getByRole('button', { name: 'Advanced' }))
    fireEvent.click(screen.getByRole('button', { name: /App version/ }))
    fireEvent.change(screen.getByLabelText('App version column'), {
      target: { value: 'app_version' },
    })
    fireEvent.change(screen.getByLabelText('Platform column'), {
      target: { value: 'platform' },
    })

    fireEvent.click(await screen.findByRole('button', { name: 'Show what this scan would create' }))

    // The panel's two lists, which the button must not contradict.
    expect(
      await screen.findByText(
        /app_version, platform — tripl already uses these, so they never become event fields/,
      ),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/created_at, payload — no field matches them/),
    ).toBeInTheDocument()

    // Two, not four. The old TS reserved set held only the event type column and
    // the time column, neither of which this draft names, so it would have
    // counted every preview column without a field definition.
    expect(screen.getByRole('button', { name: 'Create 2 fields' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create 4 fields' })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Create 2 fields' }))

    await waitFor(() => expect(bulkBodies).toHaveLength(1))
    expect(bulkBodies[0]).toEqual({
      fields: [
        { name: 'created_at', display_name: 'created_at', field_type: 'string' },
        { name: 'payload', display_name: 'payload', field_type: 'json' },
      ],
    })
  })
})
