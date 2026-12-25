import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { ActiveProjectContext } from '@/components/active-project-context'
import { AuthContext } from '@/components/auth-context'
import { authAs } from '@/test/auth'
import { ApiError } from '@/api/client'
import { metricDefinitionKey } from '@/lib/queryKeys'
import type { DataSource, EventListItem, MetricDefinitionDetailResponse, Project } from '@/types'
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
  renderMetricForm,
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

describe('MetricEditPage', () => {
  function BackButton() {
    const navigate = useNavigate()
    return createElement('button', { type: 'button', onClick: () => navigate(-1) }, 'Go back')
  }

  function renderPage(path: string, history: string[] = [], auth = authAs('member')) {
    render(
      createElement(
        AuthContext.Provider,
        { value: auth },
        createElement(SessionProject, { session: auth }, createElement(
          MemoryRouter,
          { initialEntries: [...history, path], initialIndex: history.length },
          createElement(
            Routes,
            null,
            createElement(Route, { path: '/p/:slug/metrics', element: createElement('p', null, 'catalog') }),
            createElement(Route, { path: '/p/:slug/metrics/new', element: createElement(MetricEditPage) }),
            createElement(Route, {
              path: '/p/:slug/metrics/:metricId/edit',
              element: createElement(MetricEditPage),
            }),
            createElement(Route, {
              path: '/p/:slug/monitoring/metric/:id',
              element: createElement('div', null, createElement('p', null, 'drilldown'), createElement(BackButton)),
            }),
          ),
        )),
      ),
      { wrapper },
    )
  }

  it('sends a viewer to the metric’s read view instead of a disabled form (#237)', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue(DATA_SOURCES)
    vi.mocked(metricsCatalogApi.get).mockResolvedValue(EDIT_METRIC)
    renderPage('/p/demo/metrics/metric-1/edit', [], personaAuth('viewer'))

    expect(await screen.findByText('drilldown')).toBeInTheDocument()
    expect(screen.queryByRole('group')).toBeNull()
  })

  it('sends a viewer away from "New metric" to the catalog', async () => {
    renderPage('/p/demo/metrics/new', [], personaAuth('viewer'))

    expect(await screen.findByText('catalog')).toBeInTheDocument()
  })

  it('says a missing metric is not found, with the way back and no retry (#237)', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue(DATA_SOURCES)
    vi.mocked(metricsCatalogApi.get).mockRejectedValue(new ApiError('Not found', 404))
    renderPage('/p/demo/metrics/gone/edit')

    expect(await screen.findByRole('heading', { name: 'Metric not found' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to metrics' })).toHaveAttribute('href', '/p/demo/metrics')
    expect(screen.queryByRole('button', { name: /try again|retry/i })).toBeNull()
    vi.mocked(metricsCatalogApi.get).mockReset()
  })

  it('opens the editor when data sources fail, and shows the failure in the SQL card', async () => {
    vi.mocked(dataSourcesApi.list).mockRejectedValue(new Error('warehouse list down'))
    renderPage('/p/demo/metrics/new')

    fireEvent.click(await screen.findByRole('radio', { name: /Custom SQL/ }))
    expect(await screen.findByText('Could not load data sources')).toBeInTheDocument()
    // A fact or event metric can still be written.
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    expect(screen.queryByText('Could not load data sources')).toBeNull()
  })

  it('lands on the new metric’s drilldown after create', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue(DATA_SOURCES)
    renderPage('/p/demo/metrics/new')

    fireEvent.click(await screen.findByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Checkouts' },
    })
    await pickEvent('metric-numerator', 'checkout:start')
    submit()

    expect(await screen.findByText('drilldown')).toBeInTheDocument()
  })

  it('replaces the create form in history, so Back skips the empty form', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue(DATA_SOURCES)
    renderPage('/p/demo/metrics/new', ['/p/demo/metrics'])

    fireEvent.click(await screen.findByRole('radio', { name: /From tracked events/ }))
    fireEvent.change(screen.getByLabelText('Display name', { exact: false }), {
      target: { value: 'Checkouts' },
    })
    await pickEvent('metric-numerator', 'checkout:start')
    submit()

    fireEvent.click(await screen.findByRole('button', { name: 'Go back' }))
    expect(await screen.findByText('catalog')).toBeInTheDocument()
  })
})


describe('MetricEditPage data sources of this project', () => {
  // A brand-new project beside a demo one: the demo's synthetic warehouse is
  // owned by the demo project, and the server refuses a SQL metric bound to it.
  const PROJECT = { id: 'p-blank', slug: 'blank', can_mutate: true } as Project

  function renderNewMetric(auth = authAs('member')) {
    render(
      createElement(
        AuthContext.Provider,
        { value: auth },
        createElement(
          ActiveProjectContext.Provider,
          { value: PROJECT },
          createElement(
            MemoryRouter,
            { initialEntries: ['/p/blank/metrics/new'] },
            createElement(
              Routes,
              null,
              createElement(Route, { path: '/p/:slug/metrics/new', element: createElement(MetricEditPage) }),
            ),
          ),
        ),
      ),
      { wrapper },
    )
  }

  it("does not offer another project's warehouse", async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue([
      { id: 'ds-demo', name: 'Demo warehouse demo-0793b8', project_id: 'p-demo' },
      { id: 'ds-shared', name: 'Shared warehouse', project_id: null },
      { id: 'ds-own', name: 'Own warehouse', project_id: 'p-blank' },
    ] as unknown as DataSource[])
    renderNewMetric()

    fireEvent.click(await screen.findByRole('radio', { name: /Custom SQL/ }))

    const select = document.getElementById('metric-sql-data-source')!
    expect([...select.querySelectorAll('option')].map(option => option.textContent)).toEqual([
      'Select data source…',
      'Shared warehouse',
      'Own warehouse',
    ])
  })

  it('says the project has none, and who can connect one, instead of an empty select', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue([
      { id: 'ds-demo', name: 'Demo warehouse demo-0793b8', project_id: 'p-demo' },
    ] as unknown as DataSource[])
    renderNewMetric()

    fireEvent.click(await screen.findByRole('radio', { name: /Custom SQL/ }))

    expect(screen.getByText(/No data source in this project yet/)).toBeInTheDocument()
    expect(screen.getByText(/An owner has to connect one first/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Connect one' })).toBeNull()
    expect(document.querySelector('select#metric-sql-data-source')).toBeNull()
  })

  it('gives an owner the way to connect one', async () => {
    vi.mocked(dataSourcesApi.list).mockResolvedValue([])
    renderNewMetric(authAs('owner'))

    fireEvent.click(await screen.findByRole('radio', { name: /Custom SQL/ }))

    expect(screen.getByRole('link', { name: 'Connect one' })).toHaveAttribute(
      'href',
      expect.stringContaining('/settings/data-sources'),
    )
  })
})


describe('MetricEditPage while the metric changes on the server', () => {
  const NEWER_SQL = 'SELECT bucket, count(*) AS value FROM events WHERE paid GROUP BY 1'

  /**
   * The editor opened on a cached copy (as after visiting the drilldown), with
   * the server's current metric arriving once the form is on screen.
   */
  async function openOnCachedCopy(stored: MetricDefinitionDetailResponse = EDIT_METRIC) {
    let arrive!: (metric: MetricDefinitionDetailResponse) => void
    let fail!: (error: Error) => void
    vi.mocked(dataSourcesApi.list).mockResolvedValue(DATA_SOURCES)
    vi.mocked(metricsCatalogApi.get).mockReturnValue(
      new Promise((resolve, reject) => {
        arrive = resolve
        fail = reject
      }),
    )
    const key = metricDefinitionKey('demo', 'metric-1')
    queryClient.setQueryData(key, stored)
    await queryClient.invalidateQueries({ queryKey: key })
    const auth = authAs('member')
    render(
      <AuthContext.Provider value={auth}>
        <SessionProject session={auth}>
          <MemoryRouter initialEntries={['/p/demo/metrics/metric-1/edit']}>
            <Routes>
              <Route path="/p/:slug/metrics/:metricId/edit" element={<MetricEditPage />} />
              <Route path="/p/:slug/metrics" element={<p>catalog</p>} />
            </Routes>
          </MemoryRouter>
        </SessionProject>
      </AuthContext.Provider>,
      { wrapper },
    )
    await screen.findByRole('radio', { name: /Custom SQL/ })
    return {
      // The query tells its readers on a timer of its own, one tick later.
      serverSends: (change: Partial<MetricDefinitionDetailResponse>) =>
        act(async () => {
          arrive({ ...stored, ...change })
          await new Promise(resolve => setTimeout(resolve, 10))
        }),
      /** Any later version, after the first answer. */
      serverSendsAgain: (change: Partial<MetricDefinitionDetailResponse>) =>
        act(async () => {
          queryClient.setQueryData(key, { ...stored, ...change })
          await new Promise(resolve => setTimeout(resolve, 10))
        }),
      serverFails: (error: Error) => act(async () => fail(error)),
    }
  }

  const describeMetric = (text: string) =>
    fireEvent.change(document.getElementById('metric-description')!, { target: { value: text } })
  const sentPatch = async () => {
    await waitFor(() => expect(metricsCatalogApi.update).toHaveBeenCalledTimes(1))
    return at(vi.mocked(metricsCatalogApi.update).mock.calls, 0)[2]
  }

  it.each([
    ['before', false],
    ['after', true],
  ])('keeps an archived metric archived when the edit was typed %s the news', async (_when, newsFirst) => {
    const { serverSends } = await openOnCachedCopy()

    if (!newsFirst) describeMetric('Paid orders')
    await serverSends({ status: 'archived' })
    if (newsFirst) describeMetric('Paid orders')

    expect(document.getElementById('metric-status')).toHaveValue('archived')
    expect(document.getElementById('metric-description')).toHaveValue('Paid orders')
    submit()
    expect(await sentPatch()).toEqual({ description: 'Paid orders' })
  })

  it('does not put an old status back even when the news never came', async () => {
    await openOnCachedCopy()
    describeMetric('Paid orders')
    submit()
    expect(await sentPatch()).toEqual({ description: 'Paid orders' })
  })

  it("takes in a colleague's new query without warning that this save deletes history", async () => {
    const { serverSends } = await openOnCachedCopy()
    describeMetric('Paid orders')
    await serverSends({ config: { metric_sql: NEWER_SQL, time_column: 'bucket' } })

    expect(screen.getByLabelText('Metric SQL')).toHaveValue(NEWER_SQL)
    expect(screen.queryByText(/Saving deletes its collected values/)).toBeNull()
    submit()
    expect(await sentPatch()).toEqual({ description: 'Paid orders' })
  })

  it("keeps the author's own query over a colleague's, and asks before saving it", async () => {
    const { serverSends } = await openOnCachedCopy()
    const mine = 'SELECT bucket, sum(1) AS value FROM events GROUP BY 1'
    fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: mine } })
    await serverSends({ config: { metric_sql: NEWER_SQL, time_column: 'bucket' }, status: 'archived' })

    expect(screen.getByLabelText('Metric SQL')).toHaveValue(mine)
    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))
    const patch = await sentPatch()
    expect(Object.keys(patch)).toEqual(['definition'])
    expect(patch.definition).toMatchObject({ config: { metric_sql: mine } })
  })

  it("adds the author's breakdown to one a colleague added", async () => {
    const { serverSends } = await openOnCachedCopy()
    showDimensions()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Break down by country' }))
    await serverSends({ breakdown_columns: ['platform'] })

    submit()
    expect(await sentPatch()).toEqual({ breakdown_columns: ['platform', 'country'] })
  })

  it("does not mix the stored kind's new breakdowns into a draft of another kind", async () => {
    const { serverSends } = await openOnCachedCopy()
    fireEvent.click(screen.getByRole('radio', { name: /From tracked events/ }))
    await pickEvent('metric-numerator', 'checkout:done')
    await serverSends({ breakdown_columns: ['platform'], app_version_column: 'app_version' })

    submit()
    fireEvent.click(await screen.findByRole('button', { name: 'Save and delete history' }))
    // Cleared, not carried over: the new kind has no such columns.
    expect(await sentPatch()).toMatchObject({
      breakdown_columns: [],
      app_version_column: null,
      definition: { kind: 'event_composition' },
    })
  })

  const pickKind = (name: RegExp) => fireEvent.click(screen.getByRole('radio', { name }))
  /** Whether closing the tab now would ask about unsaved changes. */
  const asksBeforeLeaving = () => {
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    return event.defaultPrevented
  }

  describe.each([
    ['while another kind is selected', true],
    ['after coming back to the stored kind', false],
  ])('a change that arrives %s', (_when, whileAway) => {
    /** Look at another kind and come back, with the server's change landing on the way. */
    async function visitAnotherKind(
      stored: MetricDefinitionDetailResponse,
      change: Partial<MetricDefinitionDetailResponse>,
      whatElse: () => void = () => {},
    ) {
      const { serverSends } = await openOnCachedCopy(stored)
      whatElse()
      pickKind(/From a fact table/)
      if (whileAway) await serverSends(change)
      pickKind(/Custom SQL/)
      if (!whileAway) await serverSends(change)
    }

    it.each<[string, Partial<MetricDefinitionDetailResponse>, Partial<MetricDefinitionDetailResponse>]>([
      ['added breakdown', { breakdown_columns: ['platform'] }, {}],
      ['removed breakdown', { breakdown_columns: [] }, { breakdown_columns: ['platform'] }],
      ['app-version column', { app_version_column: 'app_version' }, {}],
      ['platform column', { platform_column: 'platform' }, {}],
      ['query', { config: { metric_sql: NEWER_SQL, time_column: 'bucket' } }, {}],
      ['interval', { interval: '1d', replay_chunk_interval: '1d' }, {}],
    ])("is kept by the save: a colleague's %s", async (_what, change, before) => {
      await visitAnotherKind({ ...EDIT_METRIC, ...before }, change)

      expect(asksBeforeLeaving()).toBe(false)
      describeMetric('Paid orders')
      submit()
      expect(await sentPatch()).toEqual({ description: 'Paid orders' })
    })

    it("is joined with the author's own breakdown", async () => {
      await visitAnotherKind(EDIT_METRIC, { breakdown_columns: ['platform'] }, () => {
        showDimensions()
        fireEvent.click(screen.getByRole('checkbox', { name: 'Break down by country' }))
      })
      submit()
      expect(await sentPatch()).toEqual({ breakdown_columns: ['platform', 'country'] })
    })

    it("does not replace the author's own query", async () => {
      const mine = 'SELECT bucket, sum(1) AS value FROM events GROUP BY 1'
      await visitAnotherKind(
        EDIT_METRIC,
        { config: { metric_sql: NEWER_SQL, time_column: 'bucket' } },
        () => fireEvent.change(screen.getByLabelText('Metric SQL'), { target: { value: mine } }),
      )
      expect(screen.getByLabelText('Metric SQL')).toHaveValue(mine)
    })
  })

  it('has nothing to save once an edit of a filtered fact metric is taken back after a refetch', async () => {
    const operand = {
      fact_table_id: 'ft-1',
      row_filters: ['completed'],
      conditions: [{ column: 'user_id', operator: 'eq', value: 'u-1' }],
      filter_sql: 'amount > 0',
    }
    const { serverSends, serverSendsAgain } = await openOnCachedCopy({
      ...EDIT_METRIC,
      kind: 'fact',
      data_source_id: null,
      fact_table_id: 'ft-1',
      replay_chunk_interval: null,
      composition: 'single',
      config: operand,
    } as unknown as MetricDefinitionDetailResponse)
    const setInterval = (value: string) =>
      fireEvent.change(document.getElementById('metric-fact-interval')!, { target: { value } })

    setInterval('1d')
    // A scheduled collection finished: the same definition, a new object.
    await serverSends({ updated_at: '2026-06-21T00:00:00Z' })
    expect(asksBeforeLeaving()).toBe(true)
    setInterval('1h')
    expect(asksBeforeLeaving()).toBe(false)

    // And a colleague's definition is taken in, not overwritten.
    await serverSendsAgain({ config: { ...operand, filter_sql: 'amount > 5' } })
    expect(screen.getByDisplayValue('amount > 5')).toBeInTheDocument()
    expect(asksBeforeLeaving()).toBe(false)
  })

  it.each([
    ['a server error', new Error('warehouse is down'), /Could not refresh this metric/],
    ['a deleted metric', new ApiError('Not found', 404), /this metric no longer exists/],
  ])('keeps the draft on screen when the refresh ends in %s', async (_name, error, notice) => {
    const { serverFails } = await openOnCachedCopy()
    describeMetric('Paid orders')
    await serverFails(error)

    expect(await screen.findByText(notice)).toBeInTheDocument()
    expect(document.getElementById('metric-description')).toHaveValue('Paid orders')
    expect(screen.queryByRole('heading', { name: 'Metric not found' })).toBeNull()
  })

  it('closes without a request when nothing was changed', async () => {
    const { onClose } = renderForm(EDIT_METRIC)
    submit()
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(metricsCatalogApi.update).not.toHaveBeenCalled()
  })
})

