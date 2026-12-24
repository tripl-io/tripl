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
  pickEvent,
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

describe('MetricForm create status', () => {
  async function fillEventMetric() {
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Checkouts' },
    })
    await pickEvent('metric-numerator', 'checkout:start')
  }

  it('creates an active metric from the primary button, with no Status select', async () => {
    renderForm()
    expect(document.getElementById('metric-status')).toBeNull()

    await fillEventMetric()
    fireEvent.click(screen.getByRole('button', { name: 'Create metric' }))

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({ status: 'active' }),
    )
  })

  it('parks the metric as a draft from "Save as draft"', async () => {
    renderForm()
    await fillEventMetric()
    fireEvent.click(screen.getByRole('button', { name: 'Save as draft' }))

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(metricsCatalogApi.create).toHaveBeenCalledWith(
      'demo',
      expect.objectContaining({ status: 'draft' }),
    )
  })

  it('keeps Status on edit and says only active metrics are collected', () => {
    renderForm(EDIT_METRIC)

    expect(screen.getByLabelText('Status')).toBeInTheDocument()
    expect(
      screen.getByText(/Only active metrics are collected on schedule and monitored/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save as draft' })).toBeNull()
  })
})

describe('MetricForm unit, colour and template', () => {
  it('fills in % when an event metric becomes a ratio with no unit', () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(document.getElementById('metric-composition')!, { target: { value: 'ratio' } })

    expect(document.getElementById('metric-unit')).toHaveValue('%')
    expect(screen.getByText(/Set to % for a ratio/)).toBeInTheDocument()
  })

  it('keeps a unit the author already set when the metric becomes a ratio', () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Use unit users' }))
    fireEvent.change(document.getElementById('metric-composition')!, { target: { value: 'ratio' } })

    expect(document.getElementById('metric-unit')).toHaveValue('users')
  })

  it('picks a colour from the swatches', () => {
    renderForm()
    // Colour sits in the "More options" fold.
    fireEvent.click(screen.getByRole('button', { name: /More options/ }))
    const sky = screen.getByRole('button', { name: 'Sky' })
    expect(sky).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(sky)
    expect(sky).toHaveAttribute('aria-pressed', 'true')
    expect(document.getElementById('metric-color')).toHaveValue('#0ea5e9')
  })

  it('names the template that seeded the form and can reopen the gallery', () => {
    renderForm()
    fireEvent.click(screen.getByRole('button', { name: /Conversion A→B/ }))

    expect(screen.getByText(/Started from/)).toHaveTextContent('Started from Conversion A→B')
    fireEvent.click(screen.getByRole('button', { name: 'Change template' }))
    expect(screen.getByText('Start from a template')).toBeInTheDocument()
  })
})

describe('MetricForm SQL preview guard', () => {
  it('says what Preview still needs', () => {
    renderForm()
    const preview = screen.getByRole('button', { name: 'Preview' })
    expect(preview).toBeDisabled()
    expect(preview).toHaveAccessibleDescription('Pick a data source to preview.')
  })

  it('asks before creating a metric whose last preview failed', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue({
      columns: [],
      points: [],
      point_count: 0,
      truncated: false,
      error: 'Unknown column bucket',
    })
    renderForm()
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Order count' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), {
      target: { value: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1' },
    })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))
    expect(await screen.findByText('Unknown column bucket')).toBeInTheDocument()

    submit()
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/hasn't previewed successfully/)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create anyway' }))
    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
  })

  it('asks before creating a metric that was never previewed, and Cancel keeps the form', async () => {
    renderForm()
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Order count' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 1 FROM events' } })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })

    submit()
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Create a metric that hasn’t previewed?')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })

  it('creates without asking once the current query has previewed cleanly', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue({
      columns: ['bucket', 'value'],
      points: [{ bucket: '2026-07-01T00:00:00Z', value: 5 }],
      point_count: 1,
      truncated: false,
      error: null,
    })
    renderForm()
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Order count' },
    })
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 1 FROM events' } })
    fireEvent.change(document.getElementById('metric-sql-time')!, { target: { value: 'bucket' } })
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))
    expect(await screen.findByText(/Only one bucket came back/)).toBeInTheDocument()

    submit()
    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })
})

describe('MetricForm follow-ups', () => {
  it('keeps the internal name in Details and folds description and colour behind More options', () => {
    renderForm(null, DATA_SOURCES, { pickSql: false })
    const more = screen.getByRole('button', { name: /More options/ })
    expect(more).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('textbox', { name: 'Description' })).toBeNull()

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Checkout conversion' },
    })
    // A required field is never behind the fold, and is asked for once.
    expect(screen.getAllByLabelText('Internal name', { exact: false })).toHaveLength(1)
    expect(screen.getByLabelText('Internal name', { exact: false })).toHaveValue('checkout_conversion')
    expect(screen.queryByRole('button', { name: 'Change' })).toBeNull()
    expect(more.closest('[hidden]')).toBeNull()

    fireEvent.click(more)
    expect(more).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('textbox', { name: 'Description' })).toBeInTheDocument()
  })

  it('opens an edited metric with a description with the fold open', () => {
    renderForm({ ...EDIT_METRIC, description: 'Orders per day' })
    expect(screen.getByRole('button', { name: /More options/ })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('group', { name: 'Internal name' })).toBeInTheDocument()
  })

  it('starts on a fact table when the project tracks no events', async () => {
    EVENT_CATALOG = []
    renderForm(null, DATA_SOURCES, { pickSql: false })

    await waitFor(() =>
      expect(screen.getByRole('radio', { name: /From a fact table/ })).toHaveAttribute(
        'aria-checked',
        'true',
      ),
    )
    expect(screen.getByRole('link', { name: 'Add events' })).toHaveAttribute('href', '/p/demo/events')
  })

  it('starts on SQL, and links to a new fact table, when there are neither', async () => {
    EVENT_CATALOG = []
    vi.mocked(factTablesApi.list).mockResolvedValue(
      { total: 0, items: [] } as unknown as Awaited<ReturnType<typeof factTablesApi.list>>,
    )
    renderForm(null, DATA_SOURCES, { pickSql: false })

    await waitFor(() =>
      expect(screen.getByRole('radio', { name: /Custom SQL/ })).toHaveAttribute('aria-checked', 'true'),
    )
    expect(screen.getByRole('link', { name: 'Create one' })).toHaveAttribute(
      'href',
      '/p/demo/metrics/fact-tables/new',
    )
  })

  it('keeps the kind the author picked once the roster says there are no events', async () => {
    EVENT_CATALOG = []
    renderForm()
    await screen.findByRole('link', { name: 'Add events' })
    expect(screen.getByRole('radio', { name: /Custom SQL/ })).toHaveAttribute('aria-checked', 'true')
  })

  it('previews an event metric\'s series from the definition a save would send', async () => {
    vi.mocked(previewMetricSeries).mockResolvedValue({
      columns: [],
      points: [
        { bucket: '2026-09-01T10:00:00Z', value: 3 },
        { bucket: '2026-09-01T11:00:00Z', value: 4 },
      ],
      point_count: 2,
      truncated: false,
      error: null,
    })
    renderForm(null, DATA_SOURCES, { pickSql: false })
    const preview = screen.getByRole('button', { name: 'Preview' })
    expect(preview).toBeDisabled()
    expect(preview).toHaveAccessibleDescription('Pick an event to preview.')

    await pickEvent('metric-numerator', 'checkout:start')
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))

    await waitFor(() =>
      expect(previewMetricSeries).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ kind: 'event_composition', numerator_event_id: 'ev-1' }),
      ),
    )
    expect(await screen.findByText('2 buckets')).toBeInTheDocument()
  })

  it('shows a server-reported preview problem inline', async () => {
    vi.mocked(previewMetricSeries).mockResolvedValue({
      columns: [],
      points: [],
      point_count: 0,
      truncated: false,
      error: 'No counts have been collected for this event yet.',
    })
    renderForm(null, DATA_SOURCES, { pickSql: false })
    await pickEvent('metric-numerator', 'checkout:start')
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))

    expect(await screen.findByText(/No counts have been collected/)).toBeInTheDocument()
  })
})


describe('MetricForm compare with saved', () => {
  it('runs the saved and draft queries over the same window and shows the change', async () => {
    vi.mocked(metricsCatalogApi.preview)
      .mockResolvedValueOnce({
        columns: ['bucket', 'value'],
        points: [
          { bucket: '2026-07-01T00:00:00Z', value: 10 },
          { bucket: '2026-07-01T01:00:00Z', value: 10 },
        ],
        point_count: 2,
        truncated: false,
        error: null,
      })
      .mockResolvedValueOnce({
        columns: ['bucket', 'value'],
        points: [
          { bucket: '2026-07-01T00:00:00Z', value: 10 },
          { bucket: '2026-07-01T01:00:00Z', value: 15 },
        ],
        point_count: 2,
        truncated: false,
        error: null,
      })
    renderForm(EDIT_METRIC)

    fireEvent.click(screen.getByRole('button', { name: 'Compare with saved' }))

    expect(await screen.findByText(/2 buckets compared/)).toBeInTheDocument()
    expect(metricsCatalogApi.preview).toHaveBeenCalledTimes(2)
    const [savedCall, draftCall] = vi.mocked(metricsCatalogApi.preview).mock.calls
    expect(savedCall?.[1]).toMatchObject({ data_source_id: 'ds-1', time_column: 'bucket', interval: '1h' })
    expect(draftCall?.[1]).toMatchObject({ data_source_id: 'ds-1', time_column: 'bucket', interval: '1h' })
  })

  it('names the side that failed and withholds the comparison', async () => {
    vi.mocked(metricsCatalogApi.preview)
      .mockRejectedValueOnce(new Error('request timed out'))
      .mockResolvedValueOnce({
        columns: ['bucket', 'value'],
        points: [{ bucket: '2026-07-01T00:00:00Z', value: 3 }],
        point_count: 1,
        truncated: false,
        error: null,
      })
    renderForm(EDIT_METRIC)

    fireEvent.click(screen.getByRole('button', { name: 'Compare with saved' }))

    expect(await screen.findByText('Saved definition timed out.')).toBeInTheDocument()
    expect(screen.queryByText(/buckets compared/)).not.toBeInTheDocument()
  })
})


describe('MetricForm SQL results belong to the query they were run for', () => {
  type PreviewResponse = Awaited<ReturnType<typeof metricsCatalogApi.preview>>
  const RESULT: PreviewResponse = {
    columns: ['bucket', 'value'],
    points: [{ bucket: '2026-07-01T00:00:00Z', value: 5 }],
    point_count: 1,
    truncated: false,
    error: null,
  }
  const TWO_SOURCES = [
    { id: 'ds-1', name: 'Warehouse' },
    { id: 'ds-2', name: 'Lake' },
  ] as unknown as DataSource[]
  const set = (id: string, value: string) => () =>
    fireEvent.change(document.getElementById(id)!, { target: { value } })
  const EDITS: [string, () => void][] = [
    ['data source', set('metric-sql-data-source', 'ds-2')],
    ['SQL', () => fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 2 FROM events' } })],
    ['time column', set('metric-sql-time', 'ts')],
    ['value column', set('metric-sql-value', 'total')],
    ['interval', set('metric-sql-interval', '1d')],
  ]

  it.each(EDITS)('drops a comparison whose %s was edited while it ran', async (_input, edit) => {
    const finish: ((result: PreviewResponse) => void)[] = []
    vi.mocked(metricsCatalogApi.preview).mockImplementation(
      () => new Promise(resolve => { finish.push(resolve) }),
    )
    renderForm(EDIT_METRIC, TWO_SOURCES)
    fireEvent.click(screen.getByRole('button', { name: 'Compare with saved' }))
    expect(finish).toHaveLength(2)

    edit()
    // Free for a comparison of the new query at once.
    expect(screen.getByRole('button', { name: 'Compare with saved' })).toBeEnabled()
    await act(async () => finish.forEach(resolve => resolve(RESULT)))

    expect(screen.queryByText(/buckets compared/)).toBeNull()
  })

  it('shows the later comparison when the earlier one answers last', async () => {
    const finish: ((result: PreviewResponse) => void)[] = []
    vi.mocked(metricsCatalogApi.preview).mockImplementation(
      () => new Promise(resolve => { finish.push(resolve) }),
    )
    renderForm(EDIT_METRIC)
    fireEvent.click(screen.getByRole('button', { name: 'Compare with saved' }))
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: 'SELECT 2 FROM events' } })
    fireEvent.click(screen.getByRole('button', { name: 'Compare with saved' }))

    await act(async () => finish.slice(2).forEach(resolve => resolve(RESULT)))
    expect(screen.getByText(/1 buckets compared/)).toBeInTheDocument()
    await act(async () => finish.slice(0, 2).forEach(resolve => resolve(RESULT)))
    expect(screen.getByText(/1 buckets compared/)).toBeInTheDocument()
  })

  it('asks before creating from another template than the one previewed', async () => {
    vi.mocked(metricsCatalogApi.preview).mockResolvedValue(RESULT)
    renderForm()
    fireEvent.click(screen.getByRole('button', { name: /Event volume/ }))
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: 'ds-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }))
    expect(await screen.findByText(/Only one bucket came back/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Change template' }))
    fireEvent.click(screen.getByRole('button', { name: /Daily active users/ }))

    expect(screen.queryByText(/Only one bucket came back/)).toBeNull()
    submit()
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Create a metric that hasn’t previewed?')
    expect(metricsCatalogApi.create).not.toHaveBeenCalled()
  })
})
