import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import type { DataSource, EventListItem, MetricDefinitionDetailResponse } from '@/types'
import { MetricForm } from './MetricForm'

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
import { personaAuth } from '@/test/persona'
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
  makeFormWrapper,
  renderMetricForm,
  pickOption,
  pickEvent,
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

const formWrapper = ({ children }: { children: ReactNode }) => makeFormWrapper(queryClient)({ children })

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

describe('MetricForm templates', () => {
  const TEMPLATE_EDIT_METRIC = {
    id: 'metric-1',
    project_id: 'p-1',
    kind: 'sql',
    name: 'order_count',
    display_name: 'Order count',
    description: '',
    status: 'active',
    unit: null,
    color: '#6366f1',
    anomaly_detection_enabled: true,
    breakdown_columns: [],
    app_version_column: null,
    platform_column: null,
    data_source_id: 'ds-1',
    interval: '1h',
    replay_chunk_interval: '1h',
    aggregation: 'count',
    composition: null,
    numerator_event_id: null,
    denominator_event_id: null,
    reviewed: false,
    order: 0,
    config: {
      metric_sql: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1',
      time_column: 'bucket',
    },
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-20T00:00:00Z',
  } as unknown as MetricDefinitionDetailResponse

  it('shows the starter template gallery in create mode', () => {
    renderForm()

    expect(screen.getByText('Start from a template')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Daily active users/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Conversion A→B/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start from scratch' })).toBeInTheDocument()
  })

  it('seeds kind=event_composition and unit=% from the "Conversion A→B" template', () => {
    renderForm()

    fireEvent.click(screen.getByRole('button', { name: /Conversion A→B/ }))

    // The event-composition kind radio is now checked...
    expect(screen.getByRole('radio', { name: /From tracked events/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    // ...and the unit input carries the seeded '%'.
    expect((document.getElementById('metric-unit') as HTMLInputElement).value).toBe('%')
    // Picking a template dismisses the gallery, leaving the prefilled form.
    expect(screen.queryByText('Start from a template')).toBeNull()
  })

  it('dismisses the gallery and leaves an empty form on "Start from scratch"', () => {
    renderForm(null, DATA_SOURCES, { pickSql: false })

    fireEvent.click(screen.getByRole('button', { name: 'Start from scratch' }))

    expect(screen.queryByText('Start from a template')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Start from scratch' })).toBeNull()
    // The form is present and pristine: the no-SQL kind, empty display name.
    expect(
      (screen.getByLabelText('Display name', { exact: false }) as HTMLInputElement).value,
    ).toBe('')
    expect(screen.getByRole('radio', { name: /From tracked events/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(screen.getByRole('radio', { name: /Custom SQL/ })).toHaveAttribute('aria-checked', 'false')
  })

  it('brings the gallery back after "Start from scratch"', () => {
    renderForm(null, DATA_SOURCES, { pickSql: false })
    fireEvent.click(screen.getByRole('button', { name: 'Start from scratch' }))

    fireEvent.click(screen.getByRole('button', { name: 'Browse templates' }))

    expect(screen.getByText('Start from a template')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Conversion A→B/ })).toBeInTheDocument()
  })

  it('lists the kinds most approachable first and says which the project cannot use yet', async () => {
    vi.mocked(factTablesApi.list).mockResolvedValue(
      { total: 0, items: [] } as unknown as Awaited<ReturnType<typeof factTablesApi.list>>,
    )
    EVENT_CATALOG = []
    renderForm(null, DATA_SOURCES, { pickSql: false })

    const kinds = within(screen.getByRole('radiogroup', { name: 'Metric kind' })).getAllByRole('radio')
    expect(kinds.map(kind => kind.textContent)).toEqual([
      expect.stringContaining('From tracked events'),
      expect.stringContaining('From a fact table'),
      expect.stringContaining('Custom SQL'),
    ])
    expect(await screen.findByText(/No events are tracked in this project yet/)).toBeInTheDocument()
    expect(await screen.findByText(/This project has no fact tables yet/)).toBeInTheDocument()
    // Faded, not disabled: the author may still pick them and fill them in later.
    const [events, facts, sql] = within(screen.getByRole('radiogroup', { name: 'Metric kind' })).getAllByRole('radio')
    for (const kind of [events, facts]) {
      expect(kind).toHaveAttribute('data-dimmed', 'true')
      expect(kind).toBeEnabled()
    }
    expect(sql).not.toHaveAttribute('data-dimmed')
  })

  it('never shows the gallery in edit mode', () => {
    renderForm(TEMPLATE_EDIT_METRIC)

    expect(screen.queryByText('Start from a template')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Start from scratch' })).toBeNull()
    // The form renders directly.
    expect(screen.getByRole('heading', { name: 'Edit · Order count' })).toBeInTheDocument()
  })
})

describe('MetricForm starter SQL follows the selected warehouse', () => {
  // One source per engine: the starter query is dialect-specific, so which one is
  // selected decides which SQL can even run.
  const MULTI_DB_SOURCES = [
    { id: 'ds-ch', name: 'ClickHouse', db_type: 'clickhouse' },
    { id: 'ds-pg', name: 'Postgres', db_type: 'postgres' },
    { id: 'ds-bq', name: 'BigQuery', db_type: 'bigquery' },
  ] as unknown as DataSource[]

  const sqlEditor = () => screen.getByLabelText('Metric SQL') as HTMLTextAreaElement
  const pickSource = (id: string) =>
    fireEvent.change(document.getElementById('metric-sql-data-source')!, { target: { value: id } })
  const pickDauTemplate = () =>
    fireEvent.click(screen.getByRole('button', { name: /Daily active users/ }))

  it('renders the template for the source selected AFTER the template was picked', () => {
    renderForm(null, MULTI_DB_SOURCES)
    pickDauTemplate()

    pickSource('ds-bq')

    // GoogleSQL has no date_trunc('day', ts) — the form must not hand the user a
    // starter query that cannot run on the warehouse they just chose.
    expect(sqlEditor().value).toContain("TIMESTAMP_TRUNC(created_at, DAY, 'UTC')")
    expect(sqlEditor().value).not.toMatch(/date_trunc/i)
  })

  it('re-renders the template when the data source changes engine', () => {
    renderForm(null, MULTI_DB_SOURCES)
    pickDauTemplate()

    pickSource('ds-pg')
    expect(sqlEditor().value).toContain('date_bin(')

    pickSource('ds-ch')
    expect(sqlEditor().value).toContain('toStartOfInterval(')
    expect(sqlEditor().value).not.toContain('date_bin(')

    pickSource('ds-bq')
    expect(sqlEditor().value).toContain('TIMESTAMP_TRUNC(')
    expect(sqlEditor().value).not.toContain('toStartOfInterval(')
  })

  it('NEVER clobbers SQL the user has edited', () => {
    renderForm(null, MULTI_DB_SOURCES)
    pickDauTemplate()
    pickSource('ds-pg')

    const edited = 'SELECT bucket, count(*) AS value FROM my_own_table GROUP BY 1'
    fireEvent.change(sqlEditor(), { target: { value: edited } })

    // Switching the warehouse must leave the user's own query completely alone,
    // even though it is now (probably) wrong for the new engine — silently
    // rewriting someone's SQL is far worse than letting preview flag it.
    pickSource('ds-bq')
    expect(sqlEditor().value).toBe(edited)

    pickSource('ds-ch')
    expect(sqlEditor().value).toBe(edited)
  })

  it('leaves hand-written SQL alone when no template was ever picked', () => {
    renderForm(null, MULTI_DB_SOURCES)
    fireEvent.click(screen.getByRole('button', { name: 'Start from scratch' }))

    const handWritten = "SELECT date_trunc('day', ts) AS bucket, 1 AS value FROM t"
    fireEvent.change(sqlEditor(), { target: { value: handWritten } })

    pickSource('ds-bq')
    expect(sqlEditor().value).toBe(handWritten)
  })

  it('keeps re-rendering after the user switches back and forth without editing', () => {
    renderForm(null, MULTI_DB_SOURCES)
    pickDauTemplate()

    pickSource('ds-bq')
    pickSource('ds-pg')
    pickSource('ds-bq')

    // Still pristine template output, so still valid for the current engine.
    expect(sqlEditor().value).toContain("TIMESTAMP_TRUNC(created_at, DAY, 'UTC')")
  })

  it('renders the hourly event-volume template for the selected engine', () => {
    renderForm(null, MULTI_DB_SOURCES)
    fireEvent.click(screen.getByRole('button', { name: /Event volume/ }))

    pickSource('ds-bq')
    expect(sqlEditor().value).toContain("TIMESTAMP_TRUNC(created_at, HOUR, 'UTC')")
  })
})

describe('MetricForm field labels', () => {
  // The same label bug reached this form too: the settings kit's Field generates an id
  // and points its <label htmlFor> at it, but only the kit's own controls claim
  // that id. A row wrapping anything else — the read-only name, the checkbox
  // grid, the filter editor — was left with a label addressing an element that
  // did not exist, so clicking it focused nothing.
  const danglingLabels = (): string[] =>
    Array.from(document.querySelectorAll<HTMLLabelElement>('label[for]'))
      .filter(label => document.getElementById(label.htmlFor) === null)
      .map(label => label.textContent ?? '')

  it('gives every field on the SQL create form a label that resolves', () => {
    renderForm()
    showDimensions()

    expect(danglingLabels()).toEqual([])
    for (const field of [
      'Display name',
      'Internal name',
      'Description',
      'Unit',
      'Color',
      'Data source',
      'Collection interval',
      'Time column',
      'Value column',
      'App version column',
      'Platform column',
    ]) {
      expect(screen.getByLabelText(field)).toBeInTheDocument()
    }
  })

  it('names the read-only internal name row as a group instead of dangling its label', () => {
    renderForm(EDIT_METRIC)

    expect(danglingLabels()).toEqual([])
    expect(screen.getByRole('group', { name: 'Internal name' })).toBeInTheDocument()
  })

  // The filter row holds a list and two buttons, the breakdown row a grid of
  // individually-labelled checkboxes: neither has one control a <label> can
  // name, and on a fresh fact metric the filter list is empty, so the id the
  // row's first control would otherwise claim was on nothing at all.
  it('names the filter and breakdown rows as groups on a fact metric', async () => {
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /From a fact table/ }))
    await waitFor(() =>
      expect(document.querySelector('#metric-fact-table option[value="ft-1"]')).not.toBeNull(),
    )

    expect(danglingLabels()).toEqual([])
    expect(screen.getByRole('group', { name: 'Filters' })).toBeInTheDocument()
    showDimensions()
    expect(screen.getByRole('group', { name: 'Breakdown columns' })).toBeInTheDocument()
  })
})

/** Whether a reload/tab-close right now would get the browser's prompt. */
function reloadIsGuarded(): boolean {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

describe('MetricForm unsaved-changes guard', () => {
  it('arms the reload prompt only once something was typed', () => {
    renderForm(null, DATA_SOURCES, { pickSql: false })
    expect(reloadIsGuarded()).toBe(false)

    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Orders' },
    })
    expect(reloadIsGuarded()).toBe(true)
  })
})

const VIEWER = personaAuth('viewer')

describe('MetricForm for a viewer', () => {
  it('shows the SQL read-only and never asks for the editor-only schema', () => {
    render(
      createElement(
        AuthContext.Provider,
        { value: VIEWER },
        createElement(SessionProject, { session: VIEWER }, createElement(MetricForm, {
          slug: 'demo',
          metric: EDIT_METRIC,
          dataSources: DATA_SOURCES,
          onClose: vi.fn(),
        })),
      ),
      { wrapper: formWrapper },
    )

    expect(screen.getByLabelText('Metric SQL')).toHaveAttribute('readonly')
    expect(useDataSourceSchemaMock).toHaveBeenCalled()
    expect(useDataSourceSchemaMock.mock.calls.every(([dsId]) => dsId === undefined)).toBe(true)
  })

  it('asks an editor for the schema of the chosen source', () => {
    renderForm(EDIT_METRIC)

    expect(screen.getByLabelText('Metric SQL')).not.toHaveAttribute('readonly')
    expect(useDataSourceSchemaMock).toHaveBeenCalledWith('ds-1')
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


describe('MetricForm internal name', () => {
  it('derives a Latin identifier from a Cyrillic display name', () => {
    renderForm()
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Конверсия оплаты' },
    })
    expect(screen.getByLabelText('Internal name', { exact: false })).toHaveValue('konversiya_oplaty')
  })
})

describe('MetricForm after a save', () => {
  it('refreshes the drilldown caches of a redefined metric and reports the save', async () => {
    const onSaved = vi.fn()
    render(
      createElement(MetricForm, {
        slug: 'demo',
        metric: EDIT_METRIC,
        dataSources: DATA_SOURCES,
        onClose: vi.fn(),
        onSaved,
      }),
      { wrapper },
    )
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    fireEvent.change(document.getElementById('metric-sql-value')!, { target: { value: 'total' } })
    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith('updated', false))
    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
    expect(keys).toContainEqual(['monitoringMetrics', 'demo', 'metric', 'metric-1'])
    expect(keys).toContainEqual(['eventMetricBreakdowns', 'demo', 'metric', 'metric-1'])
    expect(keys).toContainEqual(['appVersionSeries', 'demo', 'metric', 'metric-1'])
  })
})


describe('MetricForm owner', () => {
  it('sends the picked owner with a new metric', async () => {
    renderForm(null, DATA_SOURCES, { pickSql: false })
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Checkouts' },
    })
    await pickEvent('metric-numerator', 'checkout:start')
    await pickOption('metric-owner', 'user-1')
    expect(screen.queryByRole('option', { name: 'Outsider' })).not.toBeInTheDocument()
    submit()

    await waitFor(() => expect(metricsCatalogApi.create).toHaveBeenCalledTimes(1))
    expect(at(vi.mocked(metricsCatalogApi.create).mock.calls, 0)[1]).toMatchObject({
      owner_id: 'user-1',
    })
  })

  it('keeps a stored owner on save, and clears it only when asked', async () => {
    renderForm({ ...EDIT_METRIC, owner_id: 'user-1' } as MetricDefinitionDetailResponse)
    await waitFor(() =>
      expect((document.getElementById('metric-owner') as HTMLSelectElement).value).toBe('user-1'),
    )
    fireEvent.change(document.getElementById('metric-owner')!, { target: { value: '' } })
    submit()

    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    expect(at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)[2]).toMatchObject({ owner_id: null })
  })
})

