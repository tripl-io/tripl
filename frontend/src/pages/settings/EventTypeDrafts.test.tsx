import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MutationCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryRouter, Link, RouterProvider } from 'react-router-dom'
import { toast } from 'sonner'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { surfaceMutationError } from '@/lib/errorFeedback'
import { projectKey, projectsKey } from '@/lib/queryKeys'
import { at } from '@/test/at'
import type { EventType, FieldDefinition } from '@/types'

import { EventTypeDetail } from './EventTypeDetailView'
import { EventTypesTab, FieldsEditor } from './EventTypesTab'

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function field(id: string, name: string, over: Partial<FieldDefinition> = {}): FieldDefinition {
  return {
    id,
    name,
    event_type_id: 'type-1',
    display_name: name,
    field_type: 'string',
    is_required: false,
    enum_options: null,
    description: '',
    order: 0,
    sensitivity: 'none',
    contract_max_bad_rate: 0,
    ...over,
  }
}

const CHECKOUT: EventType = {
  id: 'type-1',
  project_id: 'project-1',
  name: 'checkout',
  display_name: 'Checkout',
  description: 'Revenue.',
  color: '#3b82f6',
  order: 0,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  field_definitions: [
    field('f-1', 'order_id'),
    field('f-2', 'platform', { field_type: 'enum', enum_options: ['web'], order: 1 }),
  ],
}

const OWNER = {
  id: 'o-1',
  event_type_id: 'type-1',
  user_id: 'u-1',
  user_email: 'ada@x.io',
  user_name: 'Ada',
  granted_by: null,
  created_at: '2026-01-01T00:00:00Z',
}

interface Sent { method: string; url: string; body: unknown }

/** Every request the page makes; `override` answers the ones a test cares about. */
function mockApi(override: (sent: Sent) => Response | Promise<Response> | undefined = () => undefined) {
  const writes: Sent[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    const sent = { method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined }
    if (method !== 'GET') writes.push(sent)
    const answer = override(sent)
    if (answer) return answer
    if (url.includes('/impact')) return json({ items: [] })
    if (method === 'DELETE') return new Response(null, { status: 204 })
    if (url.endsWith('/event-types') && method === 'GET') return json([CHECKOUT])
    if (url.endsWith('/event-types') && method === 'POST') return json({ ...CHECKOUT, id: 'type-9' })
    if (url.endsWith('/event-type-owners') || url.endsWith('/owners')) return json([])
    if (url.includes('/users') || url.endsWith('/members')) return json([])
    if (url.includes('/events')) return json({ items: [], total: 0 })
    if (method !== 'GET') return json({ ...CHECKOUT, display_name: 'Saved' })
    return json({ items: [], total: 0 })
  })
  return writes
}

function newClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false } },
    mutationCache: new MutationCache({ onError: surfaceMutationError }),
  })
}

function renderPage(path: string, element: React.ReactNode, queryClient = newClient()) {
  const router = createMemoryRouter(
    [
      {
        path: '*',
        element: (
          <>
            <Link to="/elsewhere">Leave</Link>
            {element}
          </>
        ),
      },
      { path: '/elsewhere', element: <p>Another page</p> },
    ],
    { initialEntries: [path] },
  )
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { router, queryClient }
}

function renderDetail(tab = 'settings') {
  return renderPage(
    `/p/demo/event-types/type-1?tab=${tab}`,
    <EventTypeDetail slug="demo" eventTypeId="type-1" />,
  )
}

function renderFields() {
  return renderPage('/fields', <FieldsEditor slug="demo" eventType={CHECKOUT} branchId={null} />)
}

async function editDescription() {
  const input = await screen.findByDisplayValue('Revenue.')
  fireEvent.change(input, { target: { value: 'Rewritten.' } })
}

function selectTab(name: string) {
  const tab = screen.getByRole('tab', { name })
  fireEvent.mouseDown(tab, { button: 0, ctrlKey: false })
  fireEvent.click(tab)
}

async function answer(button: 'Keep editing' | 'Discard changes') {
  const confirm = await screen.findByRole('alertdialog', { name: 'Leave without saving?' })
  fireEvent.click(within(confirm).getByRole('button', { name: button }))
  await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
}

afterEach(() => vi.restoreAllMocks())

describe('event type owners that have not answered', () => {
  const NO_OWNERS = 'No owners — anyone can merge a branch touching this type.'

  it('claims nothing while the list is loading', async () => {
    mockApi(({ url }) => (url.endsWith('/type-1/owners') ? new Promise<Response>(() => {}) : undefined))
    renderDetail()

    expect(await screen.findByLabelText('Loading owners')).toBeInTheDocument()
    expect(screen.queryByText(NO_OWNERS)).not.toBeInTheDocument()
    expect(screen.queryByText('Open to merge')).not.toBeInTheDocument()
  })

  it('reports a failed load with a retry, and claims nothing', async () => {
    let failing = true
    mockApi(({ url }) =>
      url.endsWith('/type-1/owners')
        ? failing ? json({ detail: 'boom' }, 500) : json([OWNER])
        : undefined,
    )
    renderDetail()

    expect(await screen.findByText("Couldn't load owners")).toBeInTheDocument()
    expect(screen.queryByText(NO_OWNERS)).not.toBeInTheDocument()
    expect(screen.queryByText('Open to merge')).not.toBeInTheDocument()

    failing = false
    fireEvent.click(screen.getByRole('button', { name: /retry|try again/i }))
    expect(await screen.findByText('Owner approval')).toBeInTheDocument()
  })

  it('says "no owners" once the empty list answers', async () => {
    mockApi()
    renderDetail()
    expect(await screen.findByText(NO_OWNERS)).toBeInTheDocument()
    expect(screen.getByText('Open to merge')).toBeInTheDocument()
  })
})

describe('General card draft', () => {
  it('asks before a tab switch, and keeps the text on Keep editing', async () => {
    mockApi()
    renderDetail()
    await editDescription()

    selectTab('Summary')
    await answer('Keep editing')
    expect(screen.getByDisplayValue('Rewritten.')).toBeInTheDocument()
  })

  it('asks before leaving the page', async () => {
    mockApi()
    renderDetail()
    await editDescription()

    fireEvent.click(screen.getByRole('link', { name: 'Leave' }))
    await answer('Discard changes')
    expect(await screen.findByText('Another page')).toBeInTheDocument()
  })

  it('stays covered while a field is open, and survives its Cancel', async () => {
    mockApi()
    renderDetail()
    await editDescription()
    fireEvent.click(screen.getByRole('button', { name: 'New field' }))

    // Cancel drops the untouched field page only, so it does not ask.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(screen.getByDisplayValue('Rewritten.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'New field' }))
    fireEvent.click(screen.getByRole('link', { name: 'Leave' }))
    await answer('Keep editing')
    expect(screen.getByRole('heading', { name: 'New field' })).toBeInTheDocument()
  })

  it('does not ask after the type was deleted', async () => {
    mockApi()
    const { router } = renderDetail()
    await editDescription()

    const remove = screen.getByRole('button', { name: 'Delete' })
    await waitFor(() => expect(remove).toBeEnabled())
    fireEvent.click(remove)
    const confirm = await screen.findByRole('alertdialog', { name: 'Delete event type' })
    fireEvent.click(within(confirm).getByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/event-types$/))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })
})

describe('General card against a changing server', () => {
  const refreshed = { ...CHECKOUT, description: 'Rewritten by a colleague.' }

  it('adopts a refetched value without asking, and does not send it back', async () => {
    let server = CHECKOUT
    const writes = mockApi(({ url, method }) =>
      method === 'GET' && url.endsWith('/event-types') ? json([server]) : undefined,
    )
    const { queryClient } = renderDetail()
    await screen.findByDisplayValue('Revenue.')

    server = refreshed
    await act(() => queryClient.refetchQueries())
    expect(await screen.findByDisplayValue('Rewritten by a colleague.')).toBeInTheDocument()

    fireEvent.change(screen.getByDisplayValue('Checkout'), { target: { value: 'Purchase' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(writes).toHaveLength(1))
    expect(at(writes, 0).body).toEqual({ display_name: 'Purchase' })
  })

  it('does not ask after a save whose refetch failed', async () => {
    let failing = false
    mockApi(({ url, method }) => {
      if (method === 'PATCH') {
        failing = true
        return json({ ...CHECKOUT, description: 'Rewritten.' })
      }
      return failing && url.endsWith('/event-types') ? json({ detail: 'boom' }, 500) : undefined
    })
    renderDetail()
    await editDescription()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled())

    fireEvent.click(screen.getByRole('link', { name: 'Leave' }))
    expect(await screen.findByText('Another page')).toBeInTheDocument()
  })
})

describe('a field save still in flight', () => {
  it.each([
    { open: 'New field', save: 'Create field' },
    { open: 'Edit field order_id', save: 'Save' },
  ])('cannot be cancelled out of ($save)', async ({ open, save }) => {
    mockApi(({ method }) => (method === 'GET' ? undefined : new Promise<Response>(() => {})))
    renderFields()
    fireEvent.click(screen.getByRole('button', { name: open }))
    if (save === 'Create field') {
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'store' } })
    }
    fireEvent.click(screen.getByRole('button', { name: save }))

    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Fields' }))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
  })
})

describe('field editor', () => {
  it('does not carry a refused create onto another field, or hide its own error', async () => {
    mockApi(({ method }) => {
      if (method === 'POST') return json({ detail: 'Duplicate name' }, 409)
      if (method === 'PATCH') return json({ detail: 'Update refused' }, 409)
      return undefined
    })
    renderFields()
    fireEvent.click(screen.getByRole('button', { name: 'New field' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'order_id' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create field' }))
    expect(await screen.findByText('Duplicate name')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await answer('Discard changes')
    fireEvent.click(screen.getByRole('button', { name: 'Edit field order_id' }))
    expect(screen.queryByText('Duplicate name')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Update refused')).toBeInTheDocument()
  })

  it.each([
    { open: 'New field', save: 'Create field', method: 'POST', options: ['ios'] },
    { open: 'Edit field platform', save: 'Save', method: 'PATCH', options: ['web', 'ios'] },
  ])('saves an option still in the box ($method)', async ({ open, save, method, options }) => {
    const writes = mockApi()
    renderFields()
    fireEvent.click(screen.getByRole('button', { name: open }))
    if (method === 'POST') {
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'store' } })
      fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'enum' } })
    }
    fireEvent.change(screen.getByLabelText('Enum options'), { target: { value: ' ios ' } })
    fireEvent.click(screen.getByRole('button', { name: save }))

    await waitFor(() => expect(writes.filter((w) => w.method === method)).toHaveLength(1))
    expect(at(writes.filter((w) => w.method === method), 0).body).toMatchObject({ enum_options: options })
  })

  it('reports a refused delete on the card only', async () => {
    const toastError = vi.spyOn(toast, 'error')
    mockApi(({ method }) => (method === 'DELETE' ? json({ detail: 'In use' }, 409) : undefined))
    renderFields()
    fireEvent.click(screen.getByRole('button', { name: 'Delete field order_id' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('In use')
    expect(toastError).not.toHaveBeenCalled()
  })
})

describe('creating an event type', () => {
  it('refreshes both project reads the counts come from', async () => {
    mockApi()
    const queryClient = newClient()
    queryClient.setQueryData(projectKey('demo'), {})
    queryClient.setQueryData(projectsKey(), [])
    renderPage('/types', <EventTypesTab slug="demo" />, queryClient)

    fireEvent.click(await screen.findByRole('button', { name: 'New type' }))
    fireEvent.change(screen.getByPlaceholderText('e.g. checkout'), { target: { value: 'screen' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create type' }))

    await waitFor(() => expect(queryClient.getQueryState(projectsKey())?.isInvalidated).toBe(true))
    expect(queryClient.getQueryState(projectKey('demo'))?.isInvalidated).toBe(true)
  })
})
