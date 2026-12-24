import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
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
import {
  DATA_SOURCES,
  DS_SCHEMA,
  EVENTS,
  EVENT_TYPES,
  FACT_TABLES,
  FACT_TABLE_DETAIL,
  EDIT_METRIC,
  renderMetricForm,
  openAddFilterMenu,
  showDimensions,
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
  function fillFactIdentity(displayName: string, name: string) {
    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: displayName },
    })
    fireEvent.change(screen.getByLabelText('Internal name', { exact: false }), {
      target: { value: name },
    })
  }

  it('builds a single fact metric with a sum over a measure column', async () => {
    renderForm()
    fillFactIdentity('Total revenue', 'total_revenue')

    // Pick the fact table once the list (and its options) has loaded; its detail
    // (columns) then loads asynchronously.
    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })
    await waitFor(() => expect(factTablesApi.get).toHaveBeenCalledWith('demo', 'ft-1'))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Check filters/i })).toBeEnabled(),
    )

    // Sum requires a measure column; the dropdown appears and fills from columns.
    fireEvent.change(document.getElementById('metric-fact-aggregation')!, { target: { value: 'sum' } })
    await waitFor(() =>
      expect(document.querySelector('#metric-fact-measure option[value="amount"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-measure')!, { target: { value: 'amount' } })

    submit()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({
        kind: 'fact',
        composition: 'single',
        fact_table_id: 'ft-1',
        aggregation: 'sum',
        measure_column: 'amount',
        distinct_column: null,
        row_filters: [],
        filter_sql: null,
      }),
    )
  })

  it('combines a named filter with a free-text SQL filter via Add filter', async () => {
    renderForm()
    fillFactIdentity('Completed revenue', 'completed_revenue')

    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })
    await waitFor(() => expect(factTablesApi.get).toHaveBeenCalledWith('demo', 'ft-1'))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Check filters/i })).toBeEnabled(),
    )

    // Add a named filter (the "Named filter" option appears once the fact
    // table's named filters have loaded).
    fireEvent.click(within(await openAddFilterMenu()).getByRole('menuitem', { name: 'Named filter' }))
    fireEvent.change(screen.getByLabelText('Filter 1 named filter'), {
      target: { value: 'completed' },
    })

    // Add a free-text SQL filter.
    fireEvent.click(within(await openAddFilterMenu()).getByRole('menuitem', { name: 'SQL filter' }))
    fireEvent.change(screen.getByLabelText('Filter 2 SQL'), { target: { value: 'amount > 0' } })

    submit()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({
        kind: 'fact',
        composition: 'single',
        fact_table_id: 'ft-1',
        row_filters: ['completed'],
        // A single SQL fragment is stored verbatim; the collector wraps it.
        filter_sql: 'amount > 0',
      }),
    )
  })

  it('submits a structured condition filter for fact metrics', async () => {
    renderForm()
    fillFactIdentity('Qualified orders', 'qualified_orders')

    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })
    await waitFor(() => expect(factTablesApi.get).toHaveBeenCalledWith('demo', 'ft-1'))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Check filters/i })).toBeEnabled(),
    )

    fireEvent.click(within(await openAddFilterMenu()).getByRole('menuitem', { name: 'Condition' }))
    fireEvent.change(screen.getByLabelText('Filter 1 condition column'), {
      target: { value: 'amount' },
    })
    fireEvent.change(screen.getByLabelText('Filter 1 condition operator'), {
      target: { value: 'gt' },
    })
    fireEvent.change(screen.getByLabelText('Filter 1 condition value'), {
      target: { value: '3' },
    })

    submit()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({
        kind: 'fact',
        composition: 'single',
        fact_table_id: 'ft-1',
        conditions: [{ column: 'amount', operator: 'gt', value: 3 }],
      }),
    )
  })

  it('blocks filter checks and save until fact-table column types load', async () => {
    let resolveDetail!: (value: Awaited<ReturnType<typeof factTablesApi.get>>) => void
    vi.mocked(factTablesApi.get).mockReturnValue(
      new Promise<Awaited<ReturnType<typeof factTablesApi.get>>>(resolve => {
        resolveDetail = resolve
      }),
    )
    renderForm()
    fillFactIdentity('Qualified orders', 'qualified_orders')

    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })

    expect(await screen.findByRole('button', { name: /Check filters/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Create metric' })).toBeDisabled()

    await act(async () => {
      resolveDetail(
        FACT_TABLE_DETAIL as unknown as Awaited<ReturnType<typeof factTablesApi.get>>,
      )
    })

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Check filters/i })).toBeEnabled()
      expect(screen.getByRole('button', { name: 'Create metric' })).toBeEnabled()
    })
  })

  it('surfaces a fact-table detail failure and keeps type-dependent actions disabled', async () => {
    vi.mocked(factTablesApi.get).mockRejectedValue(new Error('Fact table details unavailable'))
    renderForm()
    fillFactIdentity('Qualified orders', 'qualified_orders')

    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })

    expect(await screen.findByText('Could not load fact table details')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Check filters/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Create metric' })).toBeDisabled()
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })

  it('rejects a sum fact metric with no measure column', async () => {
    renderForm()
    fillFactIdentity('Total revenue', 'total_revenue')

    fireEvent.change(document.getElementById('metric-fact-table')!, { target: { value: 'ft-1' } })
    fireEvent.change(document.getElementById('metric-fact-aggregation')!, { target: { value: 'sum' } })

    submit()

    expect(
      (await screen.findAllByText('A measure column is required for Sum.')).length,
    ).toBeGreaterThan(0)
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })

  it('builds a ratio fact metric with numerator and denominator operands', async () => {
    renderForm()
    fillFactIdentity('Revenue per session', 'revenue_per_session')

    fireEvent.change(document.getElementById('metric-fact-composition')!, { target: { value: 'ratio' } })

    // Both operands use count, so no measure/distinct column is required.
    await waitFor(() =>
      expect(document.querySelector('#metric-fact-num-table option[value="ft-1"]')).not.toBeNull(),
    )
    fireEvent.change(document.getElementById('metric-fact-num-table')!, { target: { value: 'ft-1' } })
    fireEvent.change(document.getElementById('metric-fact-den-table')!, { target: { value: 'ft-2' } })

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Create metric' })).toBeEnabled(),
    )
    submit()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({
        kind: 'fact',
        composition: 'ratio',
        numerator: expect.objectContaining({ fact_table_id: 'ft-1', aggregation: 'count' }),
        denominator: expect.objectContaining({ fact_table_id: 'ft-2', aggregation: 'count' }),
      }),
    )
  })

  it('renders an inline error under the display name field on submit', async () => {
    renderForm()

    submit()

    // The message appears twice: once inline under the field, once in the summary.
    const matches = await screen.findAllByText('Display name is required.')
    const alert = screen.getByRole('alert')
    const inline = matches.filter(node => !alert.contains(node))
    expect(inline).toHaveLength(1)
  })

  it('labels the event select "Event" and hides the denominator for single composition', () => {
    renderForm()

    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))

    // Default composition is single: the event select is labelled "Event".
    expect(screen.getByLabelText('Event').id).toBe('metric-numerator')
    expect(screen.queryByLabelText('Numerator event')).toBeNull()
    // No denominator select is rendered for single composition.
    expect(document.getElementById('metric-denominator')).toBeNull()
  })

  it('hides warehouse monitoring fields for an event-composition metric', () => {
    renderForm()

    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))

    expect(document.getElementById('metric-breakdowns')).toBeNull()
    expect(document.getElementById('metric-app-version')).toBeNull()
    expect(document.getElementById('metric-platform')).toBeNull()
    // Anomaly detection stays available for every kind.
    expect(screen.getByRole('checkbox', { name: 'Anomaly detection' })).toBeInTheDocument()
  })

  // Fill the three inputs the SQL preview needs (data source + SQL + time column).
  function fillSqlPreviewPrerequisites() {
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
  }

  it('enables Preview only once data source, SQL, and time column are set', () => {
    renderForm()

    const previewButton = screen.getByRole('button', { name: 'Preview' })
    expect(previewButton).toBeDisabled()

    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    // Still missing the time column.
    expect(previewButton).toBeDisabled()

    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
    expect(previewButton).toBeEnabled()
  })

  it('runs a preview and renders the bucket summary for a successful dry-run', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue({
      columns: ['bucket', 'value'],
      points: [
        { bucket: '2026-07-01T00:00:00Z', value: 1 },
        { bucket: '2026-07-01T01:00:00Z', value: 4 },
        { bucket: '2026-07-01T02:00:00Z', value: 2 },
      ],
      point_count: 3,
      truncated: false,
      error: null,
    })
    renderForm()
    fillSqlPreviewPrerequisites()

    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))

    expect(await screen.findByText('3 buckets · columns: bucket, value')).toBeInTheDocument()
    expect(metricsCatalogApi.preview).toHaveBeenCalledWith('demo', {
      data_source_id: 'ds-1',
      sql: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1',
      time_column: 'bucket',
      value_column: null,
      interval: '1h',
    })
    // No save call happens as part of previewing.
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })

  it('surfaces a warehouse/SQL error returned by the preview', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue({
      columns: [],
      points: [],
      point_count: 0,
      truncated: false,
      error: 'relation "evnts" does not exist',
    })
    renderForm()
    fillSqlPreviewPrerequisites()

    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))

    expect(await screen.findByText('relation "evnts" does not exist')).toBeInTheDocument()

    // Editing the SQL invalidates the transient result panel.
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1 -- fixed' },
    })
    expect(screen.queryByText('relation "evnts" does not exist')).toBeNull()
  })

  it('switches kind on edit without a confirm; the history warning moves to save', async () => {
    renderForm(EDIT_METRIC)

    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))

    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.getByRole('radio', { name: /From a fact table/ })).toHaveAttribute('aria-checked', 'true')
    // The consequence is on screen before Save, not only in the confirm.
    expect(screen.getByText(/Saving deletes its collected values/)).toBeInTheDocument()
  })

  it('suggests schema columns for the time column and fills on pick', async () => {
    renderForm()

    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    // Suggestions come from the tables the query names.
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    const timeInput = document.getElementById('metric-sql-time') as HTMLInputElement
    fireEvent.change(timeInput, { target: { value: 'buck' } })

    const listbox = await screen.findByRole('listbox', { name: 'Column suggestions' })
    fireEvent.click(within(listbox).getByRole('option', { name: 'bucket' }))

    expect(timeInput.value).toBe('bucket')
    expect(screen.queryByRole('listbox', { name: 'Column suggestions' })).toBeNull()
  })

  it('ticks breakdown columns and submits them in the payload', async () => {
    renderForm()

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Order count' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })

    // The picker offers the data-source schema columns as checkboxes; tick two.
    showDimensions()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Break down by platform' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Break down by country' }))
    expect(screen.getByRole('checkbox', { name: 'Break down by platform' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Break down by country' })).toBeChecked()

    submit()
    // Never previewed, so the create asks first.
    await createAnyway()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({ breakdown_columns: ['platform', 'country'] }),
    )
  })

  it('offers no free-text add input in the breakdown picker and unticks cleanly', async () => {
    renderForm()

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Order count' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })

    // Checkbox-only picker: the embedded add-column combobox that duplicated
    // the checkbox list was removed.
    showDimensions()
    const group = document.getElementById('metric-breakdowns')!
    expect(within(group).queryByRole('combobox')).toBeNull()

    const platform = screen.getByRole('checkbox', { name: 'Break down by platform' })
    fireEvent.click(platform)
    expect(platform).toBeChecked()
    fireEvent.click(platform)
    expect(platform).not.toBeChecked()

    submit()
    // Never previewed, so the create asks first.
    await createAnyway()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({ breakdown_columns: [] }),
    )
  })

  it('renders a saved breakdown column missing from the schema as a checked box', () => {
    // A custom column saved before the add-input was removed (or added via the
    // API) must stay visible and removable via the options union.
    renderForm({
      ...EDIT_METRIC,
      breakdown_columns: ['custom_dim'],
    } as unknown as MetricDefinitionDetailResponse)

    expect(screen.getByRole('checkbox', { name: 'Break down by custom_dim' })).toBeChecked()
  })

  it('keeps column inputs plain when no data source is selected', () => {
    renderForm()

    const timeInput = document.getElementById('metric-sql-time') as HTMLInputElement
    fireEvent.change(timeInput, { target: { value: 'buck' } })

    // No schema loaded -> no suggestion listbox; the field is a plain input.
    expect(screen.queryByRole('listbox', { name: 'Column suggestions' })).toBeNull()
    expect(timeInput.value).toBe('buck')
  })
})

