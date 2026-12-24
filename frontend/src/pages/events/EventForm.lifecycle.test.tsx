import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import type { Event as TEvent, EventType, MetaFieldDefinition, Project, Variable } from '@/types'
import { eventsApi } from '@/api/events'
import { planBranchesApi } from '@/api/planBranches'
import { scansApi } from '@/api/scans'
import { BranchContext } from '@/components/branch-context-internal'
import { DemoScenarioProvider } from '@/demo/DemoScenarioProvider'
import { readScenarioState, writeScenarioState } from '@/demo/scenarioModel'
import { chapterState } from '@/demo/scenarioTestState'
import { pickDate } from '@/test/pickers'
import {
  EDIT_EVENT,
  EDIT_EVENT_TYPE,
  EVENT_TYPE,
  EXISTING_EVENT,
  PRODUCT_ID_VARIABLE,
  renderEventForm,
} from '@/test/eventForm.test-helpers'
import { EventForm } from './EventForm'

vi.mock('@/api/events', () => ({
  eventsApi: {
    create: vi.fn(),
    update: vi.fn(),
    // The form probes the catalog for an event already holding the scan
    // identity it is about to claim. Defaulting to "nothing found" keeps every
    // other test on the path where the probe answers and finds no clash —
    // leaving it off the mock would make the query throw, and the tests would
    // pass for the wrong reason.
    byNames: vi.fn().mockResolvedValue({ items: [] }),
    // The successor picker's roster.
    list: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    // Resolves the current successor when one is set. Only fired for a
    // deprecated event that names one, so most tests never reach it.
    get: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

// Duplicate detection (F12, #265) asks the catalog as the name is typed. No
// matches by default, so every other test stays on the quiet path.
vi.mock('@/api/duplicates', () => ({
  MAX_DUPLICATE_CANDIDATES: 500,
  duplicatesApi: {
    check: vi.fn().mockResolvedValue({ items: [], threshold: 0.88 }),
    clusters: vi.fn(),
    dismiss: vi.fn(),
  },
}))

vi.mock('@/api/projectMembers', () => ({
  projectMembersApi: {
    list: vi.fn().mockResolvedValue([]),
  },
}))
vi.mock('@/api/users', () => ({
  usersApi: { list: vi.fn().mockResolvedValue([]) },
}))
vi.mock('@/api/planBranches', () => ({
  planBranchesApi: { list: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
}))
vi.mock('@/api/scans', () => ({
  scansApi: {
    list: vi.fn().mockResolvedValue([]),
  },
}))

// useAiStatus fires aiApi.status under the hood; stub it so no real request runs.
vi.mock('@/api/ai', () => ({
  aiApi: {
    status: vi.fn().mockResolvedValue({ enabled: false }),
    describeEvent: vi.fn(),
  },
}))

let queryClient: QueryClient

const renderForm = (
  event: TEvent | null,
  options?: {
    eventTypes?: EventType[]
    metaFields?: MetaFieldDefinition[]
    projectVariables?: Variable[]
  },
) => renderEventForm(queryClient, event, options)

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // clearAllMocks keeps implementations, so a scan list one test set would
  // otherwise leak into the next; start each from the empty project.
  vi.mocked(scansApi.list).mockResolvedValue([])
  vi.mocked(eventsApi.byNames).mockResolvedValue({ items: [] })
  // Also the name-convention sample: no events, no convention.
  vi.mocked(eventsApi.list).mockResolvedValue({ items: [], total: 0 } as never)
})

afterEach(() => {
  queryClient.clear()
  vi.clearAllMocks()
})

describe('EventForm — coached demo scenario', () => {
  const SLUG = 'demo'

  const demoProject = {
    id: 'p-1',
    name: 'Demo',
    slug: SLUG,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    is_demo: true,
    generation_status: 'ready',
  } as unknown as Project

  function renderCoachedEditEvent(event: TEvent = EDIT_EVENT, eventType: EventType = EDIT_EVENT_TYPE) {
    return render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(
          MemoryRouter,
          { initialEntries: [`/p/${SLUG}/events/purchase/ev-1/edit`] },
          createElement(
            DemoScenarioProvider,
            { project: demoProject, pollIntervalMs: 10_000, children: null },
            createElement(EventForm, {
              slug: SLUG,
              eventTypes: [eventType],
              metaFields: [],
              projectVariables: [PRODUCT_ID_VARIABLE],
              event,
              onClose: () => {},
            }),
          ),
        ),
      ),
    )
  }

  afterEach(() => {
    window.localStorage.clear()
  })

  it('coaches a documented Product ID and then restores the seeded property token', async () => {
    writeScenarioState(SLUG, chapterState('edit-event', 'edit-event/set-value'))

    renderCoachedEditEvent()

    const productId = screen.getByLabelText('Product ID')
    expect(productId).toHaveAttribute('role', 'combobox')
    expect(productId).toHaveValue('${product_id}')
    const coachTarget = productId.closest('[data-coach-target="edit-event/set-value"]')
    expect(coachTarget).not.toBeNull()
    expect(coachTarget).toHaveClass('max-w-[320px]')
    expect(coachTarget).toContainElement(productId)
    expect(
      screen.getByText(
        'Type prod_monthly into Product ID — one of the documented values listed under the field. The guide moves on by itself; do not save yet.',
      ),
    ).toBeInTheDocument()
    fireEvent.change(productId, { target: { value: 'prod_monthly' } })

    await waitFor(() =>
      expect(readScenarioState(SLUG).chapters['edit-event']?.step).toBe('edit-event/set-token'),
    )
    expect(
      screen.getByText(
        'Now put the property back: a property such as ${product_id} stands for every documented value at once.',
      ),
    ).toBeInTheDocument()

    fireEvent.change(productId, { target: { value: '$' } })
    fireEvent.mouseDown(screen.getByRole('option', { name: /\$\{product_id\}/ }))

    await waitFor(() => {
      expect(readScenarioState(SLUG).chapters['edit-event']?.step).toBe('edit-event/save')
      expect(screen.getByLabelText('Product ID')).toHaveValue('${product_id}')
    })
    expect(screen.getByText('Save the event — the tracking plan updates immediately.')).toBeInTheDocument()
  })

  it('rings the token in the list under Product ID only, not under another field', async () => {
    writeScenarioState(SLUG, chapterState('edit-event', 'edit-event/set-token'))
    const [productIdField] = EDIT_EVENT_TYPE.field_definitions
    const withPlan = {
      ...EDIT_EVENT_TYPE,
      field_definitions: [
        productIdField,
        { ...productIdField, id: 'field-plan', name: 'plan', display_name: 'Plan', order: 1 },
      ],
    } as unknown as EventType
    renderCoachedEditEvent(
      {
        ...EDIT_EVENT,
        field_values: [{ field_definition_id: 'field-product-id', value: 'prod_monthly' }],
      } as TEvent,
      withPlan,
    )

    // Every field's list offers the same property; a ring on it under Plan
    // sent the token into the wrong field, and the step never completed.
    fireEvent.change(screen.getByLabelText('Plan'), { target: { value: '$' } })
    const underPlan = await screen.findByRole('option', { name: /\$\{product_id\}/ })
    expect(underPlan).not.toHaveAttribute('data-coach-target')

    fireEvent.mouseDown(document.body)
    fireEvent.change(screen.getByLabelText('Product ID'), { target: { value: '$' } })
    expect(await screen.findByRole('option', { name: /\$\{product_id\}/ })).toHaveAttribute(
      'data-coach-target',
      'edit-event/set-token@then',
    )
  })

  it('catches up when the rendered Product ID already satisfies the active step', async () => {
    writeScenarioState(SLUG, chapterState('edit-event', 'edit-event/set-value'))
    renderCoachedEditEvent({
      ...EDIT_EVENT,
      field_values: [{ field_definition_id: 'field-product-id', value: 'prod_monthly' }],
    } as TEvent)

    await waitFor(() =>
      expect(readScenarioState(SLUG).chapters['edit-event']?.step).toBe('edit-event/set-token'),
    )
    expect(
      screen.getByText(
        'Now put the property back: a property such as ${product_id} stands for every documented value at once.',
      ),
    ).toBeInTheDocument()
  })

  it("completes the edit-event chapter's save step through the real save mutation", async () => {
    writeScenarioState(SLUG, chapterState('edit-event', 'edit-event/save'))
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)

    render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(
          MemoryRouter,
          { initialEntries: [`/p/${SLUG}/events/all/ev-1/edit`] },
          createElement(
            DemoScenarioProvider,
            { project: demoProject, pollIntervalMs: 10_000, children: null },
            createElement(EventForm, {
              slug: SLUG,
              eventTypes: [EVENT_TYPE],
              metaFields: [],
              projectVariables: [],
              event: EXISTING_EVENT,
              onClose: () => {},
            }),
          ),
        ),
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))

    await waitFor(() =>
      expect(readScenarioState(SLUG).chapters['edit-event']?.status).toBe('completed'),
    )
  })
})


describe('EventForm ticket prefill from the branch name', () => {
  const JIRA_FIELD: MetaFieldDefinition = {
    id: 'mf-jira',
    project_id: 'project-1',
    name: 'jira',
    display_name: 'Jira',
    field_type: 'string',
    is_required: false,
    enum_options: null,
    default_value: null,
    link_template: 'https://jira.example/browse/${value}',
    order: 0,
    sensitivity: 'none',
  }

  function renderInBranch(
    event: TEvent | null,
    branchName: string,
    { deferred = false }: { deferred?: boolean } = {},
  ) {
    const list = { items: [{ id: 'b-proj', name: branchName, kind: 'working' }], total: 1 } as never
    let release = () => {}
    if (deferred) {
      vi.mocked(planBranchesApi.list).mockReturnValue(
        new Promise(resolve => {
          release = () => resolve(list)
        }),
      )
    } else {
      vi.mocked(planBranchesApi.list).mockResolvedValue(list)
    }
    render(
      createElement(EventForm, {
        slug: 'demo',
        eventTypes: [EVENT_TYPE],
        metaFields: [JIRA_FIELD],
        projectVariables: [],
        event,
        onClose: () => {},
      }),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(
            QueryClientProvider,
            { client: queryClient },
            createElement(
              BranchContext.Provider,
              { value: { branchId: 'b-proj', setBranchId: () => {}, slug: 'demo' } },
              createElement(MemoryRouter, null, children),
            ),
          ),
      },
    )
    return { release }
  }

  it('fills the linking meta field with the key the branch is named after', async () => {
    renderInBranch(null, 'PROJ-4770')
    await waitFor(() => expect(screen.getByLabelText('Jira')).toHaveValue('PROJ-4770'))
  })

  it('leaves a branch not named after a ticket, and an existing event, alone', async () => {
    renderInBranch(null, 'checkout-v2')
    await waitFor(() => expect(planBranchesApi.list).toHaveBeenCalled())
    expect(screen.getByLabelText('Jira')).toHaveValue('')
  })

  it('leaves a field the reader cleared before the branch list arrived alone', async () => {
    const { release } = renderInBranch(null, 'PROJ-4770', { deferred: true })
    const jira = screen.getByLabelText('Jira')
    fireEvent.change(jira, { target: { value: 'PROJ-1' } })
    fireEvent.change(jira, { target: { value: '' } })

    release()
    // The branch has arrived and the prefill effect has had its turn.
    await waitFor(() => expect(planBranchesApi.list).toHaveBeenCalled())
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 50))
    })
    expect(jira).toHaveValue('')
  })

  it('never overwrites what an existing event already holds', async () => {
    const existing = {
      ...EXISTING_EVENT,
      meta_values: [{ meta_field_definition_id: 'mf-jira', value: 'PROJ-1' }],
    } as unknown as TEvent
    renderInBranch(existing, 'PROJ-4770')
    expect(screen.getByLabelText('Jira')).toHaveValue('PROJ-1')
    expect(planBranchesApi.list).not.toHaveBeenCalled()
  })
})


describe('EventForm successor', () => {
  const DEPRECATED = {
    ...EXISTING_EVENT,
    status: 'deprecated',
  } as unknown as TEvent

  it('offers replacements from the catalog and sends the one picked', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    vi.mocked(eventsApi.list).mockResolvedValue({
      items: [
        { id: 'ev-1', name: 'checkout:completed' },
        { id: 'ev-2', name: 'checkout:done' },
      ],
      total: 2,
    } as never)
    // Picking a successor reads it by id; answer with the event picked.
    vi.mocked(eventsApi.get).mockResolvedValue({ id: 'ev-2', name: 'checkout:done' } as never)
    renderForm(DEPRECATED)

    // Wait for the OPTION, not the field: the select renders the moment the
    // status is deprecated, and changing it before the roster lands would set a
    // value no option carries — a silent no-op that passes for the wrong reason.
    await screen.findByRole('option', { name: 'checkout:done' })
    const select = screen.getByLabelText('Replaced by')
    // The event being edited is not offered as its own replacement — the
    // server answers 400, and offering it invites the trip.
    expect(within(select).queryByRole('option', { name: 'checkout:completed' })).toBeNull()

    fireEvent.change(select, { target: { value: 'ev-2' } })
    expect(select).toHaveValue('ev-2')
    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))

    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        expect.objectContaining({ superseded_by_event_id: 'ev-2' }),
        null,
      ),
    )
  })

  it('says how many events the search did not show', async () => {
    vi.mocked(eventsApi.list).mockResolvedValue({
      items: [{ id: 'ev-2', name: 'checkout:done' }],
      total: 240,
    } as never)
    renderForm(DEPRECATED)

    // A truncated roster and a complete one are otherwise indistinguishable,
    // which is the defect the variables tab already fixed for its own picker.
    expect(await screen.findByText('239 more not shown — narrow the search.')).toBeInTheDocument()
  })

  it('clears the successor when the event stops being deprecated', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    // Set explicitly rather than inherited: clearAllMocks keeps implementations,
    // so leaning on the previous test's roster would make this one pass or fail
    // by ordering.
    vi.mocked(eventsApi.list).mockResolvedValue({
      items: [{ id: 'ev-2', name: 'checkout:done' }],
      total: 1,
    } as never)
    vi.mocked(eventsApi.get).mockResolvedValue({ id: 'ev-2', name: 'checkout:done' } as never)
    renderForm({ ...DEPRECATED, superseded_by_event_id: 'ev-2' } as unknown as TEvent)

    await screen.findByRole('option', { name: 'checkout:done' })
    expect(screen.getByLabelText('Replaced by')).toHaveValue('ev-2')
    fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'live' } })
    // The control is gone with the status, and the pointer must not survive it:
    // a successor on a live event documents a retirement that was called off.
    expect(screen.queryByLabelText('Replaced by')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))
    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        expect.objectContaining({ superseded_by_event_id: null }),
        null,
      ),
    )
  })

  it('is not offered while creating, since create cannot accept it', () => {
    renderForm(null)
    fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'deprecated' } })

    expect(screen.getByLabelText('Sunset date')).toBeInTheDocument()
    expect(screen.queryByLabelText('Replaced by')).toBeNull()
  })
})


describe('EventForm sunset date zone', () => {
  // Pinned off UTC: CI runs in UTC, where local wall time and UTC coincide and
  // a form that treated the picker value as UTC would pass unnoticed.
  beforeEach(() => {
    vi.stubEnv('TZ', 'Asia/Tokyo')
  })
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('runs in a zone that is not UTC', () => {
    expect(new Date(2026, 9, 1).getTimezoneOffset()).toBe(-540)
  })

  it('shows the stored instant in local time and saves the same instant back', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    vi.mocked(eventsApi.list).mockResolvedValue({
      items: [{ id: 'ev-2', name: 'checkout:done' }],
      total: 1,
    } as never)
    vi.mocked(eventsApi.get).mockResolvedValue({ id: 'ev-2', name: 'checkout:done' } as never)
    renderForm({
      ...EXISTING_EVENT,
      status: 'deprecated',
      sunset_at: '2026-10-01T09:00:00Z',
    } as unknown as TEvent)

    // The picker shows local wall time — the zone the detail page formats in —
    // not the UTC wall time a slice of the ISO string gave.
    expect(screen.getByLabelText('Sunset date')).toHaveAttribute('data-value', '2026-10-01T18:00')

    // The date travels with the successor: together they say how it is retired.
    await screen.findByRole('option', { name: 'checkout:done' })
    fireEvent.change(screen.getByLabelText('Replaced by'), { target: { value: 'ev-2' } })
    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))
    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        expect.objectContaining({ sunset_at: '2026-10-01T09:00:00.000Z' }),
        null,
      ),
    )
  })

  it('sends a local time as the instant it names', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    renderForm({ ...EXISTING_EVENT, status: 'deprecated' } as unknown as TEvent)

    await pickDate('Sunset date', '2026-12-31', '09:00')
    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))

    // 09:00 in Tokyo is midnight UTC.
    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        expect.objectContaining({ sunset_at: '2026-12-31T00:00:00.000Z' }),
        null,
      ),
    )
  })
})


describe('EventForm successor options', () => {
  it("names each replacement's type, so namesakes can be told apart", async () => {
    vi.mocked(eventsApi.list).mockResolvedValue({
      items: [{ id: 'ev-2', name: 'checkout:done', event_type_id: 'et-1' }],
      total: 1,
    } as never)
    renderForm({ ...EXISTING_EVENT, status: 'deprecated' } as unknown as TEvent)

    expect(await screen.findByRole('option', { name: 'checkout:done · Checkout' })).toBeInTheDocument()
  })
})
