import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import { authAs } from '@/test/auth'
import { expectNoAxeViolations } from '@/test/axe'
import type { DataSource, EventListItem, MetricDefinitionDetailResponse } from '@/types'
import MetricEditPage from './MetricForm'

vi.mock('@/api/metricsCatalog', () => ({
  metricsCatalogApi: {
    create: vi.fn().mockResolvedValue({ id: 'created' }),
    update: vi.fn().mockResolvedValue({ id: 'updated' }),
    get: vi.fn(),
    preview: vi.fn(),
    previewFactOperand: vi.fn(),
  },
}))

// The event pickers search the server; `list` answers from EVENT_CATALOG the
// way the endpoint does (ILIKE on the name, `limit` rows, the true `total`).
vi.mock('@/api/events', () => ({
  eventsApi: { list: vi.fn(), get: vi.fn() },
}))
vi.mock('@/api/eventTypes', () => ({
  eventTypesApi: { list: vi.fn() },
}))
vi.mock('@/api/dataSources', () => ({
  dataSourcesApi: { list: vi.fn() },
}))
// The Owner picker lists the project's members.
vi.mock('@/api/projectMembers', () => ({
  projectMembersApi: {
    list: vi.fn().mockResolvedValue([{ user_id: 'user-1', name: 'Ana', email: 'ana@example.com', role: 'editor', added_at: '' }]),
  },
}))
vi.mock('@/api/users', () => ({
  usersApi: {
    list: vi.fn(async () => [
      { id: 'user-1', email: 'ana@example.com', name: 'Ana', role: 'editor', created_at: '2026-01-01T00:00:00Z' },
      { id: 'user-out', email: 'out@example.com', name: 'Outsider', role: 'editor', created_at: '2026-01-01T00:00:00Z' },
    ]),
  },
}))

vi.mock('@/api/factTables', () => ({
  factTablesApi: {
    list: vi.fn(),
    get: vi.fn(),
  },
}))

// The fact / event series dry run.
vi.mock('./catalogRequests', () => ({
  previewMetricSeries: vi.fn(),
}))

// CodeMirror needs real layout measurement jsdom can't provide; stub it with a
// plain textarea that forwards value/onChange/placeholder and the aria-label so
// the SQL editor stays queryable by accessible name.
vi.mock('@uiw/react-codemirror', () => ({
  default: ({
    value,
    onChange,
    placeholder,
    readOnly,
    'aria-label': ariaLabel,
    onCreateEditor,
  }: {
    value: string
    onChange: (v: string) => void
    placeholder?: string
    readOnly?: boolean
    'aria-label'?: string
    onCreateEditor?: (view: { contentDOM: HTMLElement; dom: HTMLElement }) => void
  }) => (
    <textarea
      // SqlEditor puts its id and ARIA on CodeMirror's contenteditable through
      // the editor view; the textarea stands in for that element.
      ref={el => {
        if (el) onCreateEditor?.({ contentDOM: el, dom: el })
      }}
      aria-label={ariaLabel}
      readOnly={readOnly}
      value={value}
      placeholder={placeholder}
      onChange={e => onChange(e.target.value)}
    />
  ),
}))

// The SQL editor and the column-suggestion inputs fetch the data-source schema;
// stub the hook so the form test never reaches the network. The default
// implementation (set in beforeEach) returns DS_SCHEMA once a source is picked
// and nothing otherwise, mirroring the real hook's `enabled: Boolean(dsId)`.
const { useDataSourceSchemaMock } = vi.hoisted(() => ({
  useDataSourceSchemaMock: vi.fn<(dsId?: string) => { data: unknown }>(),
}))
vi.mock('@/hooks/useDataSourceSchema', () => ({
  useDataSourceSchema: useDataSourceSchemaMock,
}))

import { metricsCatalogApi } from '@/api/metricsCatalog'
import { factTablesApi } from '@/api/factTables'
import { eventsApi } from '@/api/events'
import { eventTypesApi } from '@/api/eventTypes'
import { dataSourcesApi } from '@/api/dataSources'
import { previewMetricSeries } from './catalogRequests'
import { at } from '@/test/at'
import { SessionProject } from '@/test/PersonaProject'
import {
  DATA_SOURCES,
  DS_SCHEMA,
  EVENTS,
  EVENT_TYPES,
  FACT_TABLES,
  FACT_TABLE_DETAIL,
  EDIT_METRIC,
  makeQueryWrapper,
  renderMetricForm,
  pickOption,
  eventListbox,
  pickEvent,
  openAddFilterMenu,
  showDimensions,
  submit,
} from '@/test/metricForm.test-helpers'

// Radix drives the dropdown through pointer-capture APIs jsdom omits.
beforeAll(() => {
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  Element.prototype.setPointerCapture = vi.fn()
  Element.prototype.releasePointerCapture = vi.fn()
})

let EVENT_CATALOG: EventListItem[] = EVENTS

let queryClient: QueryClient

const wrapper = ({ children }: { children: ReactNode }) => makeQueryWrapper(queryClient)({ children })

const renderForm = (
  metric: MetricDefinitionDetailResponse | null = null,
  dataSources: DataSource[] = DATA_SOURCES,
  opts?: { pickSql?: boolean },
) => renderMetricForm(queryClient, metric, dataSources, opts)


beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  useDataSourceSchemaMock.mockReset()
  useDataSourceSchemaMock.mockImplementation((dsId?: string) => ({
    data: dsId ? DS_SCHEMA : undefined,
  }))
  vi.mocked(metricsCatalogApi.create).mockClear()
  vi.mocked(metricsCatalogApi.update).mockClear()
  vi.mocked(metricsCatalogApi.preview).mockReset()
  vi.mocked(previewMetricSeries).mockReset()
  vi.mocked(factTablesApi.list).mockReset()
  vi.mocked(factTablesApi.get).mockReset()
  vi.mocked(factTablesApi.list).mockResolvedValue(
    FACT_TABLES as unknown as Awaited<ReturnType<typeof factTablesApi.list>>,
  )
  vi.mocked(factTablesApi.get).mockResolvedValue(
    FACT_TABLE_DETAIL as unknown as Awaited<ReturnType<typeof factTablesApi.get>>,
  )
  EVENT_CATALOG = EVENTS
  vi.mocked(eventsApi.list).mockReset()
  vi.mocked(eventsApi.list).mockImplementation(async (_slug, params) => {
    const needle = (params?.search ?? '').toLowerCase()
    const matches = EVENT_CATALOG.filter(event => event.name.toLowerCase().includes(needle))
    return {
      items: matches.slice(0, params?.limit ?? 200),
      total: matches.length,
    } as unknown as Awaited<ReturnType<typeof eventsApi.list>>
  })
  vi.mocked(eventsApi.get).mockReset()
  vi.mocked(eventsApi.get).mockImplementation(async (_slug, id) => {
    const event = EVENT_CATALOG.find(candidate => candidate.id === id)
    if (!event) throw new Error('Event not found')
    return event as unknown as Awaited<ReturnType<typeof eventsApi.get>>
  })
  vi.mocked(eventTypesApi.list).mockReset()
  vi.mocked(eventTypesApi.list).mockResolvedValue(
    EVENT_TYPES as unknown as Awaited<ReturnType<typeof eventTypesApi.list>>,
  )
})

afterEach(() => {
  queryClient.clear()
})

describe('MetricForm history-loss confirm', () => {
  it('asks before saving any change of meaning and names the history loss', async () => {
    renderForm(EDIT_METRIC)

    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events WHERE ok GROUP BY 1' },
    })
    submit()

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/deletes its collected values, breakdowns and anomalies/)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(metricsCatalogApi.update).not.toHaveBeenCalled()

    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
  })

  it('asks for an interval change too, not only a kind change', async () => {
    renderForm(EDIT_METRIC)
    fireEvent.change(document.getElementById('metric-sql-interval')!, { target: { value: '1d' } })
    submit()
    expect(await screen.findByRole('alertdialog')).toBeInTheDocument()
  })

  it('saves presentation-only edits without asking', async () => {
    renderForm(EDIT_METRIC)
    fireEvent.change(document.getElementById('metric-unit')!, { target: { value: 'ms' } })
    expect(screen.queryByText(/Saving deletes its collected values/)).toBeNull()
    submit()
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  const factMetric = (config: Record<string, unknown>) =>
    ({
      ...EDIT_METRIC,
      kind: 'fact',
      data_source_id: null,
      fact_table_id: 'ft-1',
      aggregation: 'count',
      composition: 'single',
      replay_chunk_interval: null,
      config,
    }) as unknown as MetricDefinitionDetailResponse

  it('sends the untouched filters of a changed fact definition exactly as stored', async () => {
    const config = {
      filter_sql: '(amount > 0) and (user_id is not null)',
      conditions: [
        { column: 'user_id', operator: 'in', value: 'u-1' },
        { column: 'amount', operator: 'gt', value: '3' },
      ],
    }
    renderForm(factMetric(config))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save metric' })).toBeEnabled())
    expect(screen.queryByText(/Saving deletes its collected values/)).toBeNull()

    fireEvent.change(document.getElementById('metric-fact-interval')!, { target: { value: '1d' } })
    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    // Rewriting either (`AND`, `['u-1']`, `3`) would change what the author left alone.
    expect(at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)[2].definition).toMatchObject({
      filter_sql: config.filter_sql,
      conditions: config.conditions,
    })
  })

  it('leaves a stored definition it cannot reproduce alone until that definition is edited', async () => {
    renderForm(factMetric({ conditions: [{ column: 'amount', operator: 'between', value: [1, 2] }] }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save metric' })).toBeEnabled())
    // Not sent, so nothing would be deleted.
    expect(screen.queryByText(/Saving deletes its collected values/)).toBeNull()

    fireEvent.change(document.getElementById('metric-fact-interval')!, { target: { value: '1d' } })
    expect(screen.getByText(/Saving deletes its collected values/)).toBeInTheDocument()
    submit()
    expect(await screen.findByRole('alertdialog')).toBeInTheDocument()
    expect(metricsCatalogApi.update).not.toHaveBeenCalled()
  })
})

const EVENT_METRIC = {
  ...EDIT_METRIC,
  kind: 'event_composition',
  name: 'late_signups',
  display_name: 'Late signups',
  data_source_id: null,
  interval: null,
  replay_chunk_interval: null,
  aggregation: null,
  composition: 'single',
  config: {},
} as unknown as MetricDefinitionDetailResponse

describe('MetricForm event picker', () => {
  const bigCatalog = Array.from({ length: 250 }, (_, i) => ({
    id: `ev-${i}`,
    name: `event_${String(i).padStart(3, '0')}`,
  })) as unknown as EventListItem[]

  it('shows an event beyond the first page and searches the server for more', async () => {
    EVENT_CATALOG = bigCatalog
    renderForm({ ...EVENT_METRIC, numerator_event_id: 'ev-240' } as MetricDefinitionDetailResponse)

    // The stored event is resolved by id and selected, not painted as unset.
    const input = document.getElementById('metric-numerator') as HTMLInputElement
    await waitFor(() => expect(input.value).toBe('event_240'))
    expect(eventsApi.get).toHaveBeenCalledWith('demo', 'ev-240')

    // The capped roster says so as the last row of the open list.
    act(() => input.focus())
    const listbox = await eventListbox(input)
    expect(
      await within(listbox).findByRole('option', { name: '150 more — keep typing' }),
    ).toHaveAttribute('aria-disabled', 'true')

    fireEvent.change(input, { target: { value: 'event_24' } })
    await waitFor(() =>
      expect(eventsApi.list).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ search: 'event_24', limit: 100 }),
        null,
        expect.any(AbortSignal),
      ),
    )
    await pickEvent('metric-numerator', 'event_245')
    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)[2].definition).toMatchObject({
      numerator_event_id: 'ev-245',
      numerator_event_type_id: null,
    })
  })

  it('shows an event-type reference and lets it be changed to an event', async () => {
    renderForm({ ...EVENT_METRIC, numerator_event_type_id: 'event-type-1' } as MetricDefinitionDetailResponse)

    const input = document.getElementById('metric-numerator') as HTMLInputElement
    await waitFor(() => expect(input.value).toBe('Every Signup event'))

    await pickEvent('metric-numerator', 'checkout:start')
    expect(input.value).toBe('checkout:start')
    fireEvent.click(screen.getByRole('button', { name: 'Clear events' }))
    expect(input.value).toBe('')
    submit()
    // Clearing the pick is now possible, so validation catches it.
    expect((await screen.findAllByText('An event is required.')).length).toBeGreaterThan(0)
  })
})

describe('MetricForm filter validation', () => {
  it('blocks save on an incomplete filter instead of dropping it', async () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Orders' },
    })
    await pickOption('metric-fact-table', 'ft-1')
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Create metric' })).toBeEnabled(),
    )

    fireEvent.click(within(await openAddFilterMenu()).getByRole('menuitem', { name: 'Condition' }))
    fireEvent.change(screen.getByLabelText('Filter 1 condition column'), {
      target: { value: 'user_id' },
    })
    submit()

    const valueError = 'Filter 1: Enter a value for this condition.'
    expect((await screen.findAllByText(valueError)).length).toBe(2)
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Filter 1 condition column')).toHaveAttribute('aria-invalid', 'true')

    // Fixing it clears the message without another submit.
    fireEvent.change(screen.getByLabelText('Filter 1 condition value'), { target: { value: 'u1' } })
    expect(screen.queryByText(valueError)).toBeNull()
  })

  it('keeps Check filters disabled until the operand is complete', async () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    await pickOption('metric-fact-table', 'ft-1')
    fireEvent.change(document.getElementById('metric-fact-aggregation')!, { target: { value: 'sum' } })

    const check = await screen.findByRole('button', { name: /Check filters/i })
    await waitFor(() => expect(check).toHaveAccessibleDescription(/measure column is required/))
    expect(check).toBeDisabled()
    await pickOption('metric-fact-measure', 'amount')
    expect(check).toBeEnabled()
  })
})

describe('MetricForm SQL preview', () => {
  it('never paints a result for SQL that was edited while it ran', async () => {
    let resolve!: (value: Awaited<ReturnType<typeof metricsCatalogApi.preview>>) => void
    vi.mocked(metricsCatalogApi.preview).mockReturnValue(
      new Promise(r => {
        resolve = r
      }),
    )
    renderForm()
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 1 FROM events' } })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))

    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 2 FROM events' } })
    await act(async () => {
      resolve({ columns: ['bucket', 'value'], points: [], point_count: 7, truncated: false, error: null })
    })
    expect(screen.queryByText(/7 buckets/)).toBeNull()
  })

  it('clears the preview when the interval changes', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue({
      columns: ['bucket', 'value'],
      points: [],
      point_count: 0,
      truncated: false,
      error: null,
    })
    renderForm()
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 1 FROM events' } })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))

    // An empty result says what it most likely means.
    expect(await screen.findByText(/returned no rows in the preview window/)).toBeInTheDocument()
    fireEvent.change(document.getElementById('metric-sql-interval')!, { target: { value: '1d' } })
    expect(screen.queryByText(/returned no rows/)).toBeNull()
  })

  it('offers the columns the preview returned as breakdowns', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue({
      columns: ['bucket', 'value', 'region'],
      points: [{ bucket: '2026-07-01T00:00:00Z', value: 5 }],
      point_count: 1,
      truncated: false,
      error: null,
    })
    renderForm()
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 1 FROM events' } })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
    // Before a preview: only the named table's columns.
    showDimensions()
    expect(screen.getByRole('checkbox', { name: 'Break down by country' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))
    expect(await screen.findByText(/Only one bucket came back/)).toBeInTheDocument()
    expect(screen.getByText('min 5 · max 5 · last 5')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Break down by region' })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: 'Break down by country' })).toBeNull()

    // Editing the SQL invalidates the preview and the columns it returned.
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT 2 FROM events' },
    })
    expect(screen.queryByRole('checkbox', { name: 'Break down by region' })).toBeNull()
    expect(screen.getByRole('checkbox', { name: 'Break down by country' })).toBeInTheDocument()
  })
})

describe('MetricForm replay chunk', () => {
  it('drops a stored replay chunk finer than a new interval, and says so', async () => {
    renderForm({ ...EDIT_METRIC, replay_chunk_interval: '1d' } as MetricDefinitionDetailResponse)
    expect(screen.getByText(/Backfills replay in daily chunks/)).toBeInTheDocument()

    fireEvent.change(document.getElementById('metric-sql-interval')!, { target: { value: '1w' } })
    expect(screen.getByText(/will be cleared on save/)).toBeInTheDocument()

    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)[2].definition).toMatchObject({
      interval: '1w',
      replay_chunk_interval: null,
    })
  })
})

describe('MetricForm replay chunk restored', () => {
  it('brings the stored chunk back when the interval returns below it', async () => {
    renderForm({ ...EDIT_METRIC, replay_chunk_interval: '1d' } as MetricDefinitionDetailResponse)
    const interval = document.getElementById('metric-sql-interval')!

    fireEvent.change(interval, { target: { value: '1w' } })
    expect(screen.getByText(/will be cleared on save/)).toBeInTheDocument()
    fireEvent.change(interval, { target: { value: '1h' } })
    expect(screen.queryByText(/will be cleared on save/)).toBeNull()
    expect(screen.getByText(/Backfills replay in daily chunks/)).toBeInTheDocument()

    // Nothing of meaning changed, so nothing asks and the stored chunk stands.
    fireEvent.change(document.getElementById('metric-unit')!, { target: { value: 'ms' } })
    submit()
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)[2]).toEqual({ unit: 'ms' })
  })
})

describe('MetricForm validation accessibility', () => {
  it('links each invalid field to its message and focuses fields from the summary', async () => {
    renderForm()
    submit()

    const display = screen.getByLabelText('Display name', { exact: false })
    await waitFor(() => expect(display).toHaveAttribute('aria-invalid', 'true'))
    expect(display).toHaveAccessibleDescription('Display name is required.')
    // Focus lands on the first invalid field: the definition comes before the
    // name card now, so that is the data source.
    expect(document.getElementById('metric-sql-data-source')).toHaveFocus()

    const summary = screen.getByRole('alert')
    fireEvent.click(within(summary).getByRole('button', { name: 'The metric SQL query is required.' }))
    // The SQL editor's id sits on a wrapper; focus goes to its editable surface.
    expect(screen.getByLabelText('Metric SQL')).toHaveFocus()
  })

  it('has no axe violations with errors on screen, event pickers included', async () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(document.getElementById('metric-composition')!, { target: { value: 'ratio' } })
    submit()
    await screen.findAllByText('A denominator event is required for a ratio metric.')
    // Wait for both pickers' rosters, so the axe pass sees them settled.
    await waitFor(() => expect(eventsApi.list).toHaveBeenCalled())
    await act(async () => {})
    await expectNoAxeViolations(document.body)
  })

  it('drops an error once its field is fixed or no longer rendered', async () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(document.getElementById('metric-composition')!, { target: { value: 'ratio' } })
    submit()
    expect((await screen.findAllByText('A denominator event is required for a ratio metric.')).length)
      .toBeGreaterThan(0)

    fireEvent.change(document.getElementById('metric-composition')!, { target: { value: 'single' } })
    expect(screen.queryByText('A denominator event is required for a ratio metric.')).toBeNull()
  })
})

describe('MetricForm kind switch', () => {
  it('does not carry dimension columns across kinds', async () => {
    renderForm({
      ...EDIT_METRIC,
      breakdown_columns: ['platform'],
      platform_column: 'platform',
    } as unknown as MetricDefinitionDetailResponse)

    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    await pickOption('metric-fact-table', 'ft-1')
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: 'Break down by amount' })).toBeInTheDocument(),
    )
    expect(screen.queryByRole('checkbox', { name: 'Break down by platform' })).toBeNull()
    expect(document.getElementById('metric-platform')).toHaveValue('')

    // Back to the saved kind restores what was saved for it.
    fireEvent.click(screen.getByRole('radio', { name: /Custom SQL/ }))
    expect(screen.getByRole('checkbox', { name: 'Break down by platform' })).toBeChecked()
  })

  it('gives a kind back the dimensions it had earlier in the session', async () => {
    renderForm(EDIT_METRIC)
    showDimensions()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Break down by country' }))

    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    await pickOption('metric-fact-table', 'ft-1')
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Break down by amount' }))

    fireEvent.click(screen.getByRole('radio', { name: /Custom SQL/ }))
    expect(screen.getByRole('checkbox', { name: 'Break down by country' })).toBeChecked()
    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    expect(await screen.findByRole('checkbox', { name: 'Break down by amount' })).toBeChecked()
  })
})


describe('MetricEditPage header link', () => {
  it('names the catalog it leads to, even when opened from the drilldown', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue(DATA_SOURCES)
    vi.mocked(metricsCatalogApi.get).mockResolvedValue(EDIT_METRIC)
    render(
      createElement(
        AuthContext.Provider,
        { value: authAs('member') },
        createElement(SessionProject, { session: authAs('member') }, createElement(
          MemoryRouter,
          { initialEntries: ['/p/demo/monitoring/metric/metric-1', '/p/demo/metrics/metric-1/edit'], initialIndex: 1 },
          createElement(
            Routes,
            null,
            createElement(Route, { path: '/p/:slug/metrics', element: createElement('p', null, 'catalog') }),
            createElement(Route, { path: '/p/:slug/metrics/:metricId/edit', element: createElement(MetricEditPage) }),
            createElement(Route, {
              path: '/p/:slug/monitoring/metric/:id',
              element: createElement('p', null, 'drilldown'),
            }),
          ),
        )),
      ),
      { wrapper },
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Metrics' }))
    expect(await screen.findByText('catalog')).toBeInTheDocument()
    vi.mocked(metricsCatalogApi.get).mockReset()
  })
})

