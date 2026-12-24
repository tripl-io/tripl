import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { toast } from 'sonner'

import { ApiError } from '@/api/client'
import { eventCommentsApi } from '@/api/eventComments'
import { eventsApi } from '@/api/events'
import { eventTypesApi } from '@/api/eventTypes'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { variablesApi } from '@/api/variables'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { BranchContext } from '@/components/branch-context-internal'
import { eventKey, eventTypesKey, metaFieldsKey, variablesKey } from '@/lib/queryKeys'
import type { EventType } from '@/types'

import EventEditPage from './EventForm'
import { readCreatedEvents } from './createdEventsHandoff'
import { personaAuth } from '@/test/persona'
import { SessionProject } from '@/test/PersonaProject'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

vi.mock('@/api/events', () => ({
  eventsApi: {
    create: vi.fn(),
    update: vi.fn(),
    get: vi.fn(),
    list: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    byNames: vi.fn().mockResolvedValue({ items: [] }),
  },
}))
vi.mock('@/api/eventComments', () => ({
  eventCommentsApi: {
    list: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    remove: vi.fn(),
    action: vi.fn(),
  },
}))
vi.mock('@/api/eventTypes', () => ({
  eventTypesApi: { list: vi.fn() },
}))
vi.mock('@/api/metaFields', () => ({
  metaFieldsApi: { list: vi.fn().mockResolvedValue([]) },
}))
vi.mock('@/api/variables', () => ({
  variablesApi: { list: vi.fn().mockResolvedValue([]) },
}))
vi.mock('@/api/projectMembers', () => ({ projectMembersApi: { list: vi.fn().mockResolvedValue([]) } }))
vi.mock('@/api/users', () => ({
  usersApi: { list: vi.fn().mockResolvedValue([]) },
}))
vi.mock('@/api/planBranches', () => ({
  planBranchesApi: { list: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
}))
vi.mock('@/api/scans', () => ({
  scansApi: { list: vi.fn().mockResolvedValue([]) },
}))
vi.mock('@/api/ai', () => ({
  aiApi: {
    status: vi.fn().mockResolvedValue({ enabled: false }),
    describeEvent: vi.fn(),
  },
}))

const EVENT_TYPE = {
  id: 'et-1',
  name: 'checkout',
  display_name: 'Checkout',
  field_definitions: [],
} as unknown as EventType

const CREATED = {
  id: 'ev-new',
  event_type_id: 'et-1',
  name: 'checkout:completed',
  title: '',
  description: '',
  status: 'draft',
  sunset_at: null,
  metric_breakdown_columns: [],
  tags: [],
  field_values: [],
  meta_values: [],
  warnings: [],
}

let queryClient: QueryClient

beforeEach(async () => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const { eventTypesApi } = await import('@/api/eventTypes')
  vi.mocked(eventTypesApi.list).mockResolvedValue([EVENT_TYPE])
  vi.mocked(eventsApi.create).mockResolvedValue(CREATED as never)
  vi.mocked(eventsApi.get).mockResolvedValue({ ...CREATED, branch_id: null } as never)
})

afterEach(() => {
  queryClient.clear()
  vi.clearAllMocks()
})

function renderAtNew() {
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/p/demo/events/all/new']}>
        <Routes>
          <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
          <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
          <Route path="/p/:slug/events/:tab" element={<div>events list</div>} />
          <Route path="/p/:slug/events" element={<div>events list</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function fillAndCreate(note: string) {
  const composer = await screen.findByLabelText(/posted as the first comment/i)
  fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'checkout:completed' } })
  fireEvent.change(composer, { target: { value: note } })
  fireEvent.click(screen.getByRole('button', { name: 'Create event' }))
}

/**
 * "comments appeared, but only after creating and then editing
 * an event; at the moment of creating one there are no comments."
 */
describe('EventEditPage — a question raised while the event is being authored', () => {
  it('offers the discussion box on the create form, saying it is not the spec', async () => {
    renderAtNew()

    const composer = await screen.findByLabelText(/posted as the first comment/i)
    expect(composer).toBeInTheDocument()
    // The distinction is the whole reason this box is not Description: every
    // other field travels with the event into the implementer's spec.
    expect(screen.getByText(/kept out of the spec/i)).toBeInTheDocument()
  })

  it('posts the drafted note against the event that was just created', async () => {
    vi.mocked(eventCommentsApi.create).mockResolvedValue({} as never)
    renderAtNew()

    await fillAndCreate('Should this fire on cancel too?')

    await waitFor(() => expect(eventsApi.create).toHaveBeenCalled())
    // The id comes from the CREATE response, not from the route — there is no
    // event id in the route this was posted from.
    await waitFor(() =>
      expect(eventCommentsApi.create).toHaveBeenCalledWith(
        'demo',
        'ev-new',
        'Should this fire on cancel too?',
        null,
      ),
    )
  })

  it('posts nothing when the box was left empty', async () => {
    renderAtNew()

    await screen.findByLabelText(/posted as the first comment/i)
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'checkout:completed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create event' }))

    await waitFor(() => expect(eventsApi.create).toHaveBeenCalled())
    expect(eventCommentsApi.create).not.toHaveBeenCalled()
  })

  it('keeps the words when the note fails to post, on the event that now exists', async () => {
    // The event is created and the comment request fails. Closing the form here
    // would drop what the author wrote, and leaving them on a create form for
    // an event that already exists invites a duplicate.
    vi.mocked(eventCommentsApi.create).mockRejectedValue(new Error('network is down'))
    renderAtNew()

    await fillAndCreate('Does this fire on cancel?')

    // Landed on the created event, so its thread is what is on screen…
    const restored = await screen.findByLabelText('Write a comment')
    expect(restored).toHaveValue('Does this fire on cancel?')
    // …and the reason it is still a draft is stated rather than swallowed.
    expect(await screen.findByRole('alert')).toHaveTextContent(/note was not posted/i)
    expect(screen.queryByText('events list')).not.toBeInTheDocument()
  })
})

describe('EventEditPage layout and exits', () => {
  it('says the event was created, with a way to open it', async () => {
    renderAtNew()
    await screen.findByLabelText(/posted as the first comment/i)
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'checkout:completed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create event' }))

    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        'Created checkout:completed',
        expect.objectContaining({ action: expect.objectContaining({ label: 'Open' }) }),
      ),
    )
  })

  it('hands the new event to the list, which scrolls to and marks it', async () => {
    renderAtNew()
    await screen.findByLabelText(/posted as the first comment/i)
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'checkout:completed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create event' }))

    await waitFor(() => expect(readCreatedEvents('demo')).toEqual([CREATED.id]))
  })

  it('shows the form taking shape while it loads, not a sentence', async () => {
    const { eventTypesApi } = await import('@/api/eventTypes')
    vi.mocked(eventTypesApi.list).mockImplementation(() => new Promise(() => {}))
    renderAtNew()

    expect(await screen.findByRole('status')).toHaveTextContent('Loading the event form…')
  })

  it('says a missing event is not found, with the way back, and no retry', async () => {
    vi.mocked(eventsApi.get).mockRejectedValue(new ApiError('Event not found', 404))
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all/ev-gone/edit']}>
          <Routes>
            <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('heading', { name: 'Event not found' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to Events' })).toHaveAttribute('href', '/p/demo/events')
    expect(screen.queryByRole('button', { name: /try again/i })).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('puts the draft discussion note above the Create button', async () => {
    renderAtNew()

    const composer = await screen.findByLabelText(/posted as the first comment/i)
    const create = screen.getByRole('button', { name: 'Create event' })
    // An author working top to bottom reaches the note before the button that
    // creates the event and leaves the page.
    expect(composer.compareDocumentPosition(create) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it("keeps the list's query string when a cold-opened editor closes", async () => {
    function ListLocation() {
      const location = useLocation()
      return <div data-testid="list-location">{`${location.pathname}${location.search}`}</div>
    }
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all/new?branch=b-1&tag=checkout']}>
          <Routes>
            <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
            <Route path="/p/:slug/events" element={<ListLocation />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    expect(await screen.findByTestId('list-location')).toHaveTextContent(
      '/p/demo/events?branch=b-1&tag=checkout',
    )
  })

  it('Cancel on New event returns to the tab in the URL, not one step back in history', async () => {
    function ListLocation({ name }: { name: string }) {
      const location = useLocation()
      const nav = useNavigate()
      return (
        <div>
          <div data-testid="list-location">{`${name}:${location.pathname}${location.search}`}</div>
          <button type="button" onClick={() => nav(-1)}>history-back</button>
        </div>
      )
    }
    render(
      <QueryClientProvider client={queryClient}>
        {/* Archived -> Review queue -> New event: the form replaced the Review
            entry, so history holds Archived right below it. */}
        <MemoryRouter
          initialEntries={[
            '/p/demo/events/archived?q=x',
            { pathname: '/p/demo/events/review/new', search: '?q=x', state: { viaEventsList: true } },
          ]}
          initialIndex={1}
        >
          <Routes>
            <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
            <Route path="/p/:slug/events/:tab" element={<ListLocation name="tab" />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    expect(await screen.findByTestId('list-location')).toHaveTextContent('tab:/p/demo/events/review?q=x')
    // The list replaced the form entry: Back goes to what was before the form,
    // it does not reopen the blank form.
    fireEvent.click(screen.getByRole('button', { name: 'history-back' }))
    expect(await screen.findByTestId('list-location')).toHaveTextContent('tab:/p/demo/events/archived?q=x')
  })

  it('Cancel on a pushed create form (Duplicate, branch entry) steps back to where it was opened', async () => {
    function Here({ name }: { name: string }) {
      const location = useLocation()
      return <div data-testid="list-location">{`${name}:${location.pathname}${location.search}`}</div>
    }
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter
          initialEntries={['/p/demo/branches/br-1', '/p/demo/events/all/new?branch=br-1']}
          initialIndex={1}
        >
          <Routes>
            <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
            <Route path="/p/:slug/branches/:id" element={<Here name="branch" />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    expect(await screen.findByTestId('list-location')).toHaveTextContent('branch:/p/demo/branches/br-1')
  })

  it('Cancel on a cold-opened legacy URL goes to the list, not out of the app', async () => {
    // A legacy /p/ link is redirected inside the router: the key is not
    // 'default', but the browser entry is the first one (history.state.idx 0).
    window.history.replaceState({ idx: 0, key: 'cold' }, '')
    function Here({ name }: { name: string }) {
      const location = useLocation()
      return <div data-testid="list-location">{`${name}:${location.pathname}${location.search}`}</div>
    }
    try {
      render(
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={['/p/demo/branches/br-1', '/p/demo/events/all/new?q=zz']} initialIndex={1}>
            <Routes>
              <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
              <Route path="/p/:slug/events" element={<Here name="list" />} />
              <Route path="/o/:org/p/:slug/events" element={<Here name="list" />} />
              <Route path="/p/:slug/branches/:id" element={<Here name="branch" />} />
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>,
      )
      fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
      expect(await screen.findByTestId('list-location')).toHaveTextContent(/^list:.*\/events\?q=zz$/)
    } finally {
      window.history.replaceState(null, '')
    }
  })
})

describe('EventEditPage branch banner', () => {
  const BRANCHES = {
    total: 2,
    items: [
      { id: 'main-id', project_id: 'p', name: 'main', kind: 'main', status: 'merged' },
      { id: 'br-1', project_id: 'p', name: 'PROJ-1', kind: 'working', status: 'draft' },
    ],
  }

  function renderBranchEdit(mainEventId: string | null) {
    vi.mocked(planBranchesApi.list).mockResolvedValue(BRANCHES as never)
    vi.mocked(eventsApi.get).mockResolvedValue({
      ...CREATED,
      id: 'ev-branch',
      event_type: { id: 'et-1', name: 'checkout', display_name: 'Checkout' },
      source_name: null,
      order: 0,
      owner_id: null,
      reviewed: false,
      last_seen_at: null,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      branch_id: 'br-1',
      main_event_id: mainEventId,
    } as never)
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all/ev-branch/edit']}>
          <BranchContext.Provider value={{ branchId: 'br-1', setBranchId: vi.fn(), slug: 'demo' }}>
            <Routes>
              <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
            </Routes>
          </BranchContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it("opens the event's main twin when the server names one", async () => {
    renderBranchEdit('ev-main')
    const link = await screen.findByRole('link', { name: 'View main plan' })
    expect(link).toHaveAttribute('href', '/p/demo/events/all/ev-main/edit')
  })

  it('falls back to the list on main for an event created on the branch', async () => {
    renderBranchEdit(null)
    const link = await screen.findByRole('link', { name: 'View main plan' })
    expect(link).toHaveAttribute('href', '/p/demo/events')
  })
})

describe('EventEditPage on the wrong branch', () => {
  it('shows a main event opened on a branch read-only, with the switch in place of Save', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({
      total: 2,
      items: [
        { id: 'main-id', project_id: 'p', name: 'main', kind: 'main', status: 'merged' },
        { id: 'br-1', project_id: 'p', name: 'PROJ-1', kind: 'working', status: 'draft' },
      ],
    } as never)
    vi.mocked(eventsApi.get).mockResolvedValue({ ...CREATED, id: 'ev-main', branch_id: 'main-id' } as never)
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all/ev-main/edit']}>
          <BranchContext.Provider value={{ branchId: 'br-1', setBranchId: vi.fn(), slug: 'demo' }}>
            <Routes>
              <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
            </Routes>
          </BranchContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(await screen.findByText(/cannot be saved from here/)).toBeInTheDocument()
    // A save from here answered "Event not found" and lost the edit.
    expect(screen.queryByRole('button', { name: 'Save event' })).toBeNull()
    expect(document.querySelector('fieldset')).toBeDisabled()
    const switches = screen.getAllByRole('link', { name: 'Switch to main' })
    expect(switches.length).toBeGreaterThan(0)
    for (const link of switches) expect(link).toHaveAttribute('href', '/p/demo/events/all/ev-main/edit')
  })

  function renderMainEventOnBranch() {
    vi.mocked(eventsApi.get).mockResolvedValue({ ...CREATED, id: 'ev-main', branch_id: 'main-id' } as never)
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all/ev-main/edit']}>
          <BranchContext.Provider value={{ branchId: 'br-1', setBranchId: vi.fn(), slug: 'demo' }}>
            <Routes>
              <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
            </Routes>
          </BranchContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it('holds the form back until the branch list says whether it may be saved', async () => {
    // The list never answers: the form used to render editable, Save live, in
    // the meantime.
    vi.mocked(planBranchesApi.list).mockReturnValue(new Promise(() => {}) as never)
    renderMainEventOnBranch()

    await waitFor(() => expect(planBranchesApi.list).toHaveBeenCalled())
    expect(screen.getByText('Loading event…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save event' })).toBeNull()
  })

  it('still locks a row from elsewhere when the branch list fails', async () => {
    vi.mocked(planBranchesApi.list).mockRejectedValue(new Error('boom'))
    renderMainEventOnBranch()

    expect(
      await screen.findByText('This event lives outside the branch being edited, so it cannot be saved from here.'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save event' })).toBeNull()
    expect(document.querySelector('fieldset')).toBeDisabled()
  })
})

describe('EventEditPage for a viewer (#237)', () => {
  const VIEWER: AuthContextValue = personaAuth('viewer')

  function renderAsViewer(entry: string) {
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={VIEWER}>
          <SessionProject session={VIEWER}>
            <MemoryRouter initialEntries={[entry]}>
              <Routes>
                <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
                <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
                <Route path="/p/:slug/events" element={<div>events list</div>} />
                <Route path="/p/:slug/monitoring/event/:eventId" element={<div>event detail</div>} />
              </Routes>
            </MemoryRouter>
          </SessionProject>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
  }

  it('opens the event page built for reading instead of a disabled form', async () => {
    renderAsViewer('/p/demo/events/all/ev-1/edit')
    expect(await screen.findByText('event detail')).toBeInTheDocument()
    expect(document.querySelector('fieldset')).toBeNull()
  })

  it('returns a viewer from the create form to the list, saying why', async () => {
    renderAsViewer('/p/demo/events/all/new')
    expect(await screen.findByText('events list')).toBeInTheDocument()
    expect(toast.info).toHaveBeenCalledWith('Only editors can add events.', expect.anything())
  })
})

describe('EventEditPage over a cached copy of the event', () => {
  const CACHED = {
    ...CREATED,
    id: 'ev-1',
    branch_id: null,
    description: 'Old text',
    status: 'draft',
    owner_id: null,
  }
  const FRESH = { ...CACHED, title: 'New title', status: 'live' }

  function renderCachedEdit() {
    // Read minutes ago by this page or the event's own, and still in the cache.
    queryClient.setQueryData(eventKey('demo', null, 'ev-1'), CACHED)
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all/ev-1/edit']}>
          <Routes>
            <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
            <Route path="/p/:slug/events" element={<div>events list</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it('takes on what changed since, and saves only the edit', async () => {
    vi.mocked(eventsApi.get).mockResolvedValue(FRESH as never)
    vi.mocked(eventsApi.update).mockResolvedValue({ ...FRESH, description: 'My text', warnings: [] } as never)
    renderCachedEdit()

    await waitFor(() => expect(screen.getByLabelText('Title')).toHaveValue('New title'))
    expect(screen.getByLabelText('Status')).toHaveValue('live')
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'My text' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save event' }))

    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith('demo', 'ev-1', { description: 'My text' }, null),
    )
  })

  it.each([
    ['the server is down', new ApiError('boom', 500), /Could not refresh this event/],
    ['the event was deleted', new ApiError('Event not found', 404), /this event no longer exists/],
  ])('keeps the form and its draft when the refresh fails because %s', async (_case, error, message) => {
    let fail: (reason: unknown) => void = () => {}
    vi.mocked(eventsApi.get).mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    renderCachedEdit()
    fireEvent.change(await screen.findByLabelText('Description'), { target: { value: 'My text' } })

    await act(async () => fail(error))
    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(screen.getByLabelText('Description')).toHaveValue('My text')
  })

  it.each([
    ['event types', eventTypesApi, eventTypesKey],
    ['meta fields', metaFieldsApi, metaFieldsKey],
    ['properties', variablesApi, variablesKey],
  ])('keeps the form and its draft when the %s fail to refresh', async (_name, api, keyFor) => {
    vi.mocked(eventsApi.get).mockResolvedValue(FRESH as never)
    renderCachedEdit()
    fireEvent.change(await screen.findByLabelText('Description'), { target: { value: 'My text' } })

    vi.mocked(api.list).mockRejectedValueOnce(new Error('boom'))
    await act(async () => { await queryClient.refetchQueries({ queryKey: keyFor('demo', null) }) })

    expect(await screen.findByText(/Could not refresh the event types/)).toBeInTheDocument()
    expect(screen.getByLabelText('Description')).toHaveValue('My text')
  })
})

describe('EventEditPage left while the create is in flight', () => {
  it('stays where the author went, and says when the note was not posted', async () => {
    let answer: (created: never) => void = () => {}
    vi.mocked(eventsApi.create).mockImplementation(
      () => new Promise(resolve => { answer = resolve as typeof answer }),
    )
    vi.mocked(eventCommentsApi.create).mockRejectedValue(new Error('network is down'))
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/events/all', '/p/demo/events/all/new']} initialIndex={1}>
          <Link to="/elsewhere">Elsewhere</Link>
          <Routes>
            <Route path="/p/:slug/events/:tab/new" element={<EventEditPage />} />
            <Route path="/p/:slug/events/:tab/:eventId/edit" element={<EventEditPage />} />
            <Route path="/p/:slug/events/:tab" element={<div>events list</div>} />
            <Route path="/elsewhere" element={<div>another page</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await fillAndCreate('Does this fire on cancel?')
    await waitFor(() => expect(eventsApi.create).toHaveBeenCalled())

    fireEvent.click(screen.getByRole('link', { name: 'Elsewhere' }))
    await act(async () => answer(CREATED as never))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/note was not posted: network is down/)),
    )
    expect(screen.getByText('another page')).toBeInTheDocument()
  })
})
