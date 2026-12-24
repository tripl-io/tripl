import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, RouterProvider, createMemoryRouter } from 'react-router-dom'
import type { Event as TEvent, EventType, MetaFieldDefinition, Variable } from '@/types'
import { aiApi } from '@/api/ai'
import { eventsApi } from '@/api/events'
import { planBranchesApi } from '@/api/planBranches'
import { scansApi } from '@/api/scans'
import { BranchContext } from '@/components/branch-context-internal'
import { EventForm } from './EventForm'
import { pickDate } from '@/test/pickers'
import {
  EDIT_EVENT,
  EVENT_TYPE,
  JSON_TEMPLATE_EVENT_TYPE,
  KEYS_FIELD,
  createEventFormWrapper,
  renderEventForm,
} from '@/test/eventForm.test-helpers'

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

const wrapper = ({ children }: { children: ReactNode }) =>
  createEventFormWrapper(queryClient)({ children })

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

/** Whether a reload/tab-close right now would get the browser's prompt. */
function reloadIsGuarded(): boolean {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

describe('EventForm unsaved-changes guard', () => {
  it('keeps an edit typed while "Save and add another" was in flight unsaved', async () => {
    let answerCreate: (value: never) => void = () => {}
    vi.mocked(eventsApi.create).mockImplementation(
      () => new Promise(resolve => { answerCreate = resolve as (value: never) => void }),
    )
    renderForm(null)

    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Sent title' } })
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))
    await waitFor(() => expect(eventsApi.create).toHaveBeenCalled())

    // Typed after the request left, before it answered: not part of the save.
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Typed during save' } })
    await act(async () => answerCreate({ name: 'checkout:started' } as never))

    expect(await screen.findByText(/Created checkout:started/)).toBeInTheDocument()
    expect(reloadIsGuarded()).toBe(true)
  })

  it('arms the reload prompt only once the author has changed something', () => {
    renderForm(null)
    expect(reloadIsGuarded()).toBe(false)

    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Checkout completed' } })
    expect(reloadIsGuarded()).toBe(true)

    // Back to where it started: nothing is at stake again.
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: '' } })
    expect(reloadIsGuarded()).toBe(false)
  })

  it('asks before an in-app exit drops the draft, and stays put on Cancel', async () => {
    const router = createMemoryRouter(
      [
        {
          path: '/p/demo/events/all/new',
          element: createElement(EventForm, {
            slug: 'demo',
            eventTypes: [EVENT_TYPE],
            metaFields: [],
            projectVariables: [],
            event: null,
            onClose: () => void router.navigate('/p/demo/events'),
          }),
        },
        { path: '/p/demo/events', element: createElement('p', null, 'Events list') },
      ],
      { initialEntries: ['/p/demo/events/all/new'] },
    )
    render(createElement(RouterProvider, { router }), {
      wrapper: ({ children }: { children: ReactNode }) =>
        createElement(QueryClientProvider, { client: queryClient }, children),
    })

    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Checkout completed' } })
    // The form's own Cancel; the confirm is not open yet.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    // "Keep editing", not a second "Cancel" two seconds after the form's.
    const confirm = await screen.findByRole('alertdialog', { name: 'Leave without saving?' })
    fireEvent.click(within(confirm).getByRole('button', { name: 'Keep editing' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(router.state.location.pathname).toBe('/p/demo/events/all/new')
    expect(screen.getByLabelText('Title')).toHaveValue('Checkout completed')
  })

  it('does not count the branch-ticket prefill as the author\'s input', async () => {
    const jira: MetaFieldDefinition = {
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
    vi.mocked(planBranchesApi.list).mockResolvedValue(
      { items: [{ id: 'b-proj', name: 'PROJ-4770', kind: 'working' }], total: 1 } as never,
    )
    render(
      createElement(EventForm, {
        slug: 'demo',
        eventTypes: [EVENT_TYPE],
        metaFields: [jira],
        projectVariables: [],
        event: null,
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
    await waitFor(() => expect(screen.getByLabelText('Jira')).toHaveValue('PROJ-4770'))
    expect(reloadIsGuarded()).toBe(false)
  })
})

describe('EventForm following the saved event', () => {
  const STORED = {
    ...EDIT_EVENT,
    description: 'Old text',
    owner_id: null,
    tags: [{ name: 'old' }, { name: 'kept' }],
    metric_breakdown_columns: ['platform'],
    field_values: [
      { field_definition_id: 'field-variant', value: 'a' },
      { field_definition_id: 'field-payload', value: '{"n":1}' },
    ],
  } as unknown as TEvent

  // What the server answers with when a save reads the event again.
  const serverHolds = (event: TEvent) => vi.mocked(eventsApi.get).mockResolvedValue(event)

  function renderEditable(event: TEvent, onClose = vi.fn(), metaFields: MetaFieldDefinition[] = []) {
    serverHolds(event)
    const element = (next: TEvent) =>
      createElement(EventForm, {
        slug: 'demo',
        eventTypes: [JSON_TEMPLATE_EVENT_TYPE],
        metaFields,
        projectVariables: [],
        event: next,
        onClose,
      })
    const view = render(element(event), { wrapper })
    const refetched = (next: TEvent) => {
      serverHolds(next)
      view.rerender(element(next))
    }
    return { onClose, refetched, unmount: view.unmount }
  }

  const save = () => fireEvent.click(screen.getByRole('button', { name: /Save event/i }))
  const sentBody = async () => {
    await waitFor(() => expect(eventsApi.update).toHaveBeenCalled())
    return vi.mocked(eventsApi.update).mock.calls[0]?.[2]
  }

  it('shows what a refetch brought in every field not edited, and sends only the edit', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    const { refetched } = renderEditable(STORED)
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'My text' } })

    refetched({
      ...STORED,
      name: 'Trial Began',
      title: 'New title',
      description: 'Their text',
      status: 'live',
      tags: [{ name: 'theirs' }],
      field_values: [
        { field_definition_id: 'field-variant', value: 'b' },
        { field_definition_id: 'field-payload', value: '{"n":2}' },
      ],
    } as unknown as TEvent)

    expect(screen.getByLabelText(/^Name/)).toHaveValue('Trial Began')
    expect(screen.getByLabelText('Title')).toHaveValue('New title')
    expect(screen.getByLabelText('Status')).toHaveValue('live')
    expect(screen.getByText('theirs')).toBeInTheDocument()
    expect(screen.queryByText('old')).toBeNull()
    expect(screen.getByLabelText('Variant')).toHaveValue('b')
    expect(screen.getByLabelText('Value of n')).toHaveValue('2')
    expect(screen.getByLabelText('Description')).toHaveValue('My text')

    save()
    expect(await sentBody()).toEqual({ description: 'My text' })
  })

  it('keeps the tags and field values both sides changed', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    const { refetched } = renderEditable(STORED)
    fireEvent.change(screen.getByLabelText('Tags'), { target: { value: 'mine' } })
    fireEvent.keyDown(screen.getByLabelText('Tags'), { key: 'Enter' })
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: 'mine' } })

    refetched({
      ...STORED,
      tags: [{ name: 'kept' }, { name: 'theirs' }],
      field_values: [
        { field_definition_id: 'field-variant', value: 'a' },
        { field_definition_id: 'field-payload', value: '{"n":2}' },
      ],
    } as unknown as TEvent)

    save()
    expect(await sentBody()).toEqual({
      tags: ['kept', 'theirs', 'mine'],
      field_values: [
        { field_definition_id: 'field-payload', value: '{"n":2}' },
        { field_definition_id: 'field-variant', value: 'mine' },
      ],
    })
  })

  const TEAM_FIELD: MetaFieldDefinition = {
    ...KEYS_FIELD, id: 'mf-team', name: 'team', display_name: 'Team', allow_multiple: false, link_template: null, order: 1,
  }
  const metaValues = (pairs: [string, string][]) =>
    pairs.map(([meta_field_definition_id, value], i) => ({ id: `mv-${i}`, meta_field_definition_id, value }))
  const metaBody = (pairs: [string, string][]) =>
    pairs.map(([meta_field_definition_id, value]) => ({ meta_field_definition_id, value }))
  const WITH_META = {
    ...STORED,
    meta_values: metaValues([['mf-keys', 'A'], ['mf-keys', 'B'], ['mf-team', 'core']]),
  } as unknown as TEvent
  const addChip = (label: string, value: string) => {
    fireEvent.change(screen.getByLabelText(label), { target: { value } })
    fireEvent.keyDown(screen.getByLabelText(label), { key: 'Enter' })
  }

  // Every part of the event the server replaces as a whole set.
  it.each<[string, () => void, Partial<TEvent>, object]>([
    ['tags', () => addChip('Tags', 'mine'),
      { tags: [{ name: 'kept' }, { name: 'theirs' }] } as unknown as Partial<TEvent>,
      { tags: ['kept', 'theirs', 'mine'] }],
    ['metric breakdowns', () => addChip('Metric breakdowns', 'country'),
      { metric_breakdown_columns: ['platform', 'browser'] },
      { metric_breakdown_columns: ['platform', 'browser', 'country'] }],
    ['field values', () => fireEvent.change(screen.getByLabelText('Variant'), { target: { value: 'mine' } }),
      { field_values: [
        { field_definition_id: 'field-variant', value: 'a' },
        { field_definition_id: 'field-payload', value: '{"n":2}' },
      ] } as unknown as Partial<TEvent>,
      { field_values: [
        { field_definition_id: 'field-payload', value: '{"n":2}' },
        { field_definition_id: 'field-variant', value: 'mine' },
      ] }],
    ['meta values', () => fireEvent.change(screen.getByLabelText('Team'), { target: { value: 'mine' } }),
      { meta_values: metaValues([['mf-keys', 'A'], ['mf-keys', 'C'], ['mf-team', 'core']]) } as unknown as Partial<TEvent>,
      { meta_values: metaBody([['mf-keys', 'A'], ['mf-keys', 'C'], ['mf-team', 'mine']]) }],
  ])('keeps the %s a colleague saved while the form was open and never refreshed', async (_part, edit, theirs, body) => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    const { onClose } = renderEditable(WITH_META, vi.fn(), [KEYS_FIELD, TEAM_FIELD])
    edit()
    serverHolds({ ...WITH_META, title: 'Their title', status: 'live', ...theirs } as TEvent)

    save()
    expect(await sentBody()).toEqual(body)
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('writes nothing and keeps the draft when the event cannot be read before the save', async () => {
    const { onClose } = renderEditable(STORED)
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: 'mine' } })
    vi.mocked(eventsApi.get).mockRejectedValue(new Error('network is down'))

    save()
    expect(await screen.findByText('Could not save event')).toBeInTheDocument()
    expect(screen.getByLabelText('Variant')).toHaveValue('mine')
    expect(eventsApi.update).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it.each<[string, () => void, string[], string[]]>([
    ['added', () => addChip('Add Jira keys', 'MINE'), ['A', 'B', 'THEIRS'], ['A', 'B', 'THEIRS', 'MINE']],
    ['removed', () => fireEvent.click(screen.getByRole('button', { name: 'Remove A' })), ['A', 'B', 'THEIRS'], ['B', 'THEIRS']],
    ['added, while a colleague removed another', () => addChip('Add Jira keys', 'MINE'), ['A'], ['A', 'MINE']],
  ])('keeps both sides of a multi-value meta field when a value was %s here', async (_case, edit, theirs, sent) => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    const { refetched } = renderEditable(WITH_META, vi.fn(), [KEYS_FIELD, TEAM_FIELD])
    edit()
    refetched({
      ...WITH_META,
      meta_values: metaValues([...theirs.map((v): [string, string] => ['mf-keys', v]), ['mf-team', 'core']]),
    } as unknown as TEvent)

    save()
    expect(await sentBody()).toEqual({
      meta_values: metaBody([...sent.map((v): [string, string] => ['mf-keys', v]), ['mf-team', 'core']]),
    })
  })

  it('keeps the value typed into a single-value meta field both sides changed', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    const { refetched } = renderEditable(WITH_META, vi.fn(), [KEYS_FIELD, TEAM_FIELD])
    fireEvent.change(screen.getByLabelText('Team'), { target: { value: 'mine' } })
    refetched({ ...WITH_META, meta_values: metaValues([['mf-team', 'theirs']]) } as unknown as TEvent)

    save()
    expect(await sentBody()).toEqual({ meta_values: metaBody([['mf-team', 'mine']]) })
  })

  it.each<[string, () => Promise<void>]>([
    ['sunset date', () => pickDate('Sunset date', '2026-12-31', '09:00')],
    ['successor', async () => {
      await screen.findByRole('option', { name: 'checkout:done' })
      fireEvent.change(screen.getByLabelText('Replaced by'), { target: { value: 'ev-2' } })
    }],
  ])('follows a new status after Deprecated and a %s were picked and taken back', async (_part, pick) => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    vi.mocked(eventsApi.list).mockResolvedValue({ items: [{ id: 'ev-2', name: 'checkout:done' }], total: 1 } as never)
    const { refetched } = renderEditable(STORED)
    fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'deprecated' } })
    await pick()
    fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'draft' } })

    refetched({ ...STORED, status: 'live' } as TEvent)
    expect(screen.getByLabelText('Status')).toHaveValue('live')
    expect(reloadIsGuarded()).toBe(false)

    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'My text' } })
    save()
    expect(await sentBody()).toEqual({ description: 'My text' })
  })

  it('keeps a sunset date picked here when a refetch brings another status', async () => {
    const { refetched } = renderEditable({ ...STORED, status: 'deprecated' } as TEvent)
    await pickDate('Sunset date', '2026-12-31', '09:00')
    refetched({ ...STORED, status: 'live' } as TEvent)
    expect(screen.getByLabelText('Status')).toHaveValue('deprecated')
    expect(screen.getByLabelText('Sunset date')).toHaveAttribute('data-value', '2026-12-31T09:00')
  })

  it('takes a value saved meanwhile into a field that was typed in and cleared again', () => {
    const empty = { ...STORED, field_values: [] } as unknown as TEvent
    const { refetched } = renderEditable(empty)
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: 'x' } })
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: '' } })

    refetched({ ...empty, field_values: [{ field_definition_id: 'field-variant', value: 'theirs' }] } as unknown as TEvent)
    expect(screen.getByLabelText('Variant')).toHaveValue('theirs')
    expect(reloadIsGuarded()).toBe(false)
  })

  it('does not count a refetch as an unsaved change', () => {
    const { refetched } = renderEditable(STORED)
    refetched({ ...STORED, status: 'live' } as unknown as TEvent)
    expect(reloadIsGuarded()).toBe(false)
  })

  it('closes without a request when nothing was changed', async () => {
    const { onClose } = renderEditable(STORED)
    save()
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(eventsApi.update).not.toHaveBeenCalled()
  })

  it('does not navigate when the save answers after the reader has left', async () => {
    let answer: (value: never) => void = () => {}
    vi.mocked(eventsApi.update).mockImplementation(() => new Promise(resolve => { answer = resolve as typeof answer }))
    const { onClose, unmount } = renderEditable(STORED)
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'My text' } })
    save()
    await waitFor(() => expect(eventsApi.update).toHaveBeenCalled())
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    unmount()
    await act(async () => answer({ ...STORED, description: 'My text', warnings: [] } as never))

    // The save itself still counts: the caches are refreshed.
    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    expect(onClose).not.toHaveBeenCalled()
  })

  describe('Suggest with AI', () => {
    let answer: (value: { description: string }) => void
    beforeEach(() => {
      vi.mocked(aiApi.status).mockResolvedValue({ enabled: true } as never)
      vi.mocked(aiApi.describeEvent).mockImplementation(
        () => new Promise(resolve => { answer = resolve as typeof answer }),
      )
    })
    afterEach(() => {
      vi.mocked(aiApi.status).mockResolvedValue({ enabled: false } as never)
    })
    const ask = async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Suggest with AI' }))
      await waitFor(() => expect(aiApi.describeEvent).toHaveBeenCalled())
    }

    it('fills in a description nobody touched while it was being written', async () => {
      renderEditable(STORED)
      await ask()
      await act(async () => answer({ description: 'Suggested' }))
      await waitFor(() => expect(screen.getByLabelText('Description')).toHaveValue('Suggested'))
    })

    it('keeps what was typed meanwhile, and offers the suggestion beside it', async () => {
      renderEditable(STORED)
      await ask()
      fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'Typed while waiting' } })
      await act(async () => answer({ description: 'Suggested' }))

      expect(await screen.findByText('Suggested')).toBeInTheDocument()
      expect(screen.getByLabelText('Description')).toHaveValue('Typed while waiting')
      fireEvent.click(screen.getByRole('button', { name: 'Use suggestion' }))
      expect(screen.getByLabelText('Description')).toHaveValue('Suggested')
      expect(screen.queryByRole('button', { name: 'Use suggestion' })).toBeNull()
    })
  })
})


describe('EventForm pending chip text', () => {
  it('saves a tag and a column typed without pressing Enter', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null)
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.change(screen.getByLabelText('Tags'), { target: { value: 'Checkout' } })
    fireEvent.change(screen.getByLabelText('Metric breakdowns'), { target: { value: 'country' } })

    fireEvent.click(screen.getByRole('button', { name: /Create event/i }))

    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ tags: ['checkout'], metric_breakdown_columns: ['country'] }),
        null,
      ),
    )
  })

  it('turns the text into a chip when the input is left', () => {
    renderForm(null)
    const tags = screen.getByLabelText('Tags')
    fireEvent.change(tags, { target: { value: 'critical' } })
    fireEvent.blur(tags)

    expect(tags).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Remove critical tag' })).toBeInTheDocument()
  })

  it('counts text left in the tag input as an unsaved change', () => {
    renderForm(null)
    fireEvent.change(screen.getByLabelText('Tags'), { target: { value: 'critical' } })
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
  })
})

