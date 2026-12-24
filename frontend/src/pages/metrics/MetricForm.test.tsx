import { fireEvent, screen, waitFor } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DataSource, EventListItem, MetricDefinitionDetailResponse } from '@/types'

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
import {
  DATA_SOURCES,
  DS_SCHEMA,
  EVENTS,
  EVENT_TYPES,
  FACT_TABLES,
  FACT_TABLE_DETAIL,
  EDIT_METRIC,
  renderMetricForm,
  pickEvent,
  submit,
  createAnyway,
} from '@/test/metricForm.test-helpers'

// Radix drives the dropdown through pointer-capture APIs jsdom omits.
beforeAll(() => {
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  Element.prototype.setPointerCapture = vi.fn()
  Element.prototype.releasePointerCapture = vi.fn()
})

let EVENT_CATALOG: EventListItem[] = EVENTS

let queryClient: QueryClient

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

describe('MetricForm validation', () => {
  it('rejects a SQL metric that is missing required identity/config', async () => {
    renderForm()

    // SQL form with no display name, data source, or query.
    submit()

    // Each message renders both inline (under its field) and in the summary list.
    expect((await screen.findAllByText('Display name is required.')).length).toBeGreaterThan(0)
    expect(screen.getAllByText('A data source is required for a SQL metric.').length).toBeGreaterThan(0)
    expect(screen.getAllByText('The metric SQL query is required.').length).toBeGreaterThan(0)
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })

  it('requires a time column for a SQL metric', async () => {
    renderForm()

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Total revenue' },
    })
    fireEvent.change(screen.getByLabelText('Internal name', { exact: false }), {
      target: { value: 'total_revenue' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT 1 AS value' },
    })

    submit()

    expect(
      (await screen.findAllByText('A time column is required for a SQL metric.')).length,
    ).toBeGreaterThan(0)
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })

  it('creates a valid SQL metric', async () => {
    const { onClose } = renderForm()

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Order count' },
    })
    fireEvent.change(screen.getByLabelText('Internal name', { exact: false }), {
      target: { value: 'order_count' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })

    submit()
    // Never previewed, so the create asks first.
    await createAnyway()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({
        kind: 'sql',
        data_source_id: 'ds-1',
        name: 'order_count',
        display_name: 'Order count',
      }),
    )
    // No `order`: the contract lists it optional and the backend appends a
    // metric that names no position.
    const payload = at(vi.mocked(metricsCatalogApi.create).mock.calls, 0)[1]
    expect(payload).not.toHaveProperty('order')
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('pre-fills the internal name from the display name in snake_case until edited', () => {
    renderForm()

    const display = screen.getByLabelText('Display name', { exact: false })
    fireEvent.change(display, { target: { value: 'Checkout Conversion!' } })
    const internal = screen.getByLabelText('Internal name', { exact: false }) as HTMLInputElement
    expect(internal.value).toBe('checkout_conversion')

    // Editing the internal name directly stops further auto-derivation.
    fireEvent.change(internal, { target: { value: 'my_metric' } })
    fireEvent.change(display, { target: { value: 'Something Else' } })
    expect(
      (screen.getByLabelText('Internal name', { exact: false }) as HTMLInputElement).value,
    ).toBe('my_metric')
  })

  it('keeps the internal name read-only and renders editable kind/config in edit mode', () => {
    renderForm(EDIT_METRIC)

    expect(screen.getByRole('heading', { name: 'Edit · Order count' })).toBeInTheDocument()
    // Internal name is shown as text, not an editable input. Queried by role
    // because the row itself is now named "Internal name" — it holds no control,
    // so it is a labelled group rather than a <label> pointing at nothing.
    expect(screen.queryByRole('textbox', { name: /Internal name/ })).toBeNull()
    expect(document.getElementById('metric-name')).toBeNull()
    expect(screen.getByText('order_count')).toBeInTheDocument()
    // The kind-specific config is editable after creation.
    expect(document.getElementById('metric-sql-data-source')).not.toBeNull()
    expect(screen.getByLabelText('Metric SQL')).toBeInTheDocument()
    expect(document.getElementById('metric-sql-time')).not.toBeNull()
  })

  it('saves a presentation edit alone, without resending the definition or the status', async () => {
    const { onClose } = renderForm(EDIT_METRIC)

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Orders / hour' },
    })

    submit()

    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)).toEqual([
      'demo',
      'metric-1',
      { display_name: 'Orders / hour' },
    ])
    expect(screen.queryByText('The metric SQL query is required.')).toBeNull()
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('round-trips an existing fact ratio definition without dropping numerator config', async () => {
    const metric = {
      ...EDIT_METRIC,
      kind: 'fact',
      name: 'revenue_per_session',
      display_name: 'Revenue / session',
      data_source_id: null,
      interval: '1h',
      replay_chunk_interval: '15m',
      fact_table_id: 'ft-1',
      aggregation: 'sum',
      composition: 'ratio',
      config: {
        numerator: {
          fact_table_id: 'ft-1',
          aggregation: 'sum',
          measure_column: 'amount',
          row_filters: ['completed'],
          filter_sql: 'amount > 0',
        },
        denominator: {
          fact_table_id: 'ft-2',
          aggregation: 'count_distinct',
          distinct_column: 'session_id',
        },
      },
    } as unknown as MetricDefinitionDetailResponse

    renderForm(metric)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save metric' })).toBeEnabled())
    fireEvent.change(document.getElementById('metric-fact-num-aggregation')!, { target: { value: 'avg' } })
    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))

    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.update).toHaveBeenCalledWith(
      'demo',
      'metric-1',
      expect.objectContaining({
        definition: expect.objectContaining({
          kind: 'fact',
          composition: 'ratio',
          replay_chunk_interval: '15m',
          numerator: expect.objectContaining({
            fact_table_id: 'ft-1',
            aggregation: 'avg',
            measure_column: 'amount',
            row_filters: ['completed'],
            // Verbatim: loading and saving an untouched filter must not add parens.
            filter_sql: 'amount > 0',
          }),
          denominator: expect.objectContaining({
            fact_table_id: 'ft-2',
            aggregation: 'count_distinct',
            distinct_column: 'session_id',
          }),
        }),
      }),
    )
  })

  it('preserves event-type refs for existing event-composition metrics', async () => {
    const metric = {
      ...EDIT_METRIC,
      kind: 'event_composition',
      name: 'signup_type_count',
      display_name: 'Signup type count',
      data_source_id: null,
      interval: null,
      replay_chunk_interval: null,
      aggregation: null,
      composition: 'single',
      numerator_event_id: null,
      numerator_event_type_id: 'event-type-1',
      config: {},
    } as unknown as MetricDefinitionDetailResponse

    renderForm(metric)
    fireEvent.change(document.getElementById('metric-composition')!, {
      target: { value: 'per_distinct_user' },
    })
    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))

    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.update).toHaveBeenCalledWith(
      'demo',
      'metric-1',
      expect.objectContaining({
        definition: expect.objectContaining({
          kind: 'event_composition',
          composition: 'per_distinct_user',
          numerator_event_id: null,
          numerator_event_type_id: 'event-type-1',
          denominator_event_id: null,
          denominator_event_type_id: null,
        }),
      }),
    )
  })

  it('validates editable SQL config in edit mode', async () => {
    renderForm(EDIT_METRIC)

    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: '   ' } })

    submit()

    expect(
      (await screen.findAllByText('The metric SQL query is required.')).length,
    ).toBeGreaterThan(0)
    expect(metricsCatalogApi.update).not.toHaveBeenCalled()
  })

  it('updates an existing SQL metric into a single fact metric definition', async () => {
    renderForm(EDIT_METRIC)

    // Switching kind applies at once; the history-loss confirm comes at save.
    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })
    fireEvent.change(document.getElementById('metric-fact-aggregation')!, { target: { value: 'sum' } })
    await waitFor(() =>
      expect(document.querySelector('#metric-fact-measure option[value="amount"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-measure')!, { target: { value: 'amount' } })

    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))

    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.update).toHaveBeenCalledWith(
      'demo',
      'metric-1',
      expect.objectContaining({
        definition: expect.objectContaining({
          kind: 'fact',
          composition: 'single',
          interval: '1h',
          fact_table_id: 'ft-1',
          aggregation: 'sum',
          measure_column: 'amount',
          distinct_column: null,
          row_filters: [],
          filter_sql: null,
        }),
      }),
    )
  })

  it('still requires a display name when editing', async () => {
    renderForm(EDIT_METRIC)

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: '   ' },
    })

    submit()

    expect((await screen.findAllByText('Display name is required.')).length).toBeGreaterThan(0)
    expect(metricsCatalogApi.update).not.toHaveBeenCalled()
  })

  it('requires a denominator for a ratio event_composition, then accepts one', async () => {
    renderForm()

    // Switch to event composition.
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Checkout ratio' },
    })
    fireEvent.change(screen.getByLabelText('Internal name', { exact: false }), {
      target: { value: 'checkout_ratio' },
    })
    fireEvent.change(document.getElementById('metric-composition')!, { target: { value: 'ratio' } })
    await pickEvent('metric-numerator', 'checkout:done')

    submit()

    expect(
      (await screen.findAllByText('A denominator event is required for a ratio metric.')).length,
    ).toBeGreaterThan(0)
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()

    // Provide the denominator and resubmit.
    await pickEvent('metric-denominator', 'checkout:start')
    submit()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({
        kind: 'event_composition',
        composition: 'ratio',
        numerator_event_id: 'ev-2',
        denominator_event_id: 'ev-1',
      }),
    )
  })
})
