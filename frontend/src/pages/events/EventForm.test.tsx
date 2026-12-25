import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Event as TEvent, EventType, MetaFieldDefinition, Variable } from '@/types'
import { eventsApi } from '@/api/events'
import { scansApi } from '@/api/scans'
import { projectMembersApi } from '@/api/projectMembers'
import { usersApi } from '@/api/users'
import { EventForm } from './EventForm'
import { expectNoAxeViolations } from '@/test/axe'
import {
  EDIT_EVENT,
  EDIT_EVENT_TYPE,
  EVENT_TYPE,
  EXISTING_EVENT,
  JSON_TEMPLATE_EVENT_TYPE,
  TEMPLATE_EVENT_TYPE,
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

describe('EventForm event-type field', () => {
  it('disables the event-type select and shows the immutability helper when editing', () => {
    renderForm(EXISTING_EVENT)

    expect(screen.getByLabelText('Event type', { exact: false })).toBeDisabled()
    expect(screen.getByText("Can't be changed after creation.")).toBeInTheDocument()
  })

  it('keeps the event-type select editable with no helper when creating', () => {
    renderForm(null)

    expect(screen.getByLabelText('Event type', { exact: false })).toBeEnabled()
    expect(screen.queryByText("Can't be changed after creation.")).not.toBeInTheDocument()
  })
})

describe('EventForm name field', () => {
  it('suggests no invented convention when the type has no events to learn from', () => {
    renderForm(null)

    // "e.g. checkout:completed" sat next to catalogs named another way; with no
    // names of the type's own to show, the one rule that holds in every project
    // is that it must match what is sent.
    expect(screen.getByLabelText(/Name/)).toHaveAttribute('placeholder', 'The exact name the app sends')
  })

  it("offers one of the type's own names as the example, and points out a name in another style", async () => {
    vi.mocked(eventsApi.list).mockResolvedValue({
      items: [
        { id: 'ev-a', name: 'Home Screen View' },
        { id: 'ev-b', name: 'Settings Screen View' },
        { id: 'ev-c', name: 'Spot Screen View' },
      ],
      total: 3,
    } as never)
    renderForm(null)

    await waitFor(() =>
      expect(screen.getByLabelText(/Name/)).toHaveAttribute('placeholder', 'e.g. Home Screen View'),
    )
    expect(eventsApi.list).toHaveBeenCalledWith(
      'demo',
      { event_type_id: 'et-1', limit: 20 },
      null,
      expect.anything(),
    )

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:completed' } })
    expect(screen.getByText(/events look like “Home Screen View”/)).toBeInTheDocument()
    // A pointer, never a block.
    expect(screen.getByRole('button', { name: /Create event/i })).not.toBeDisabled()

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'Profile Screen View' } })
    expect(screen.queryByText(/events look like/)).not.toBeInTheDocument()
  })
})


describe('EventForm save and add another', () => {
  it('creates the event without closing or clearing entered values', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    vi.mocked(scansApi.list).mockResolvedValue([])
    const onClose = vi.fn()
    render(
      createElement(EventForm, {
        slug: 'demo',
        eventTypes: [JSON_TEMPLATE_EVENT_TYPE],
        metaFields: [],
        projectVariables: [],
        event: null,
        onClose,
      }),
      { wrapper },
    )

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'Starts checkout.' } })
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: 'b2' } })
    // The raw JSON view: the property grid opens first (F23).
    fireEvent.click(screen.getByRole('button', { name: 'Edit JSON' }))
    fireEvent.change(screen.getByLabelText('Payload'), { target: { value: '{"source":"cta"}' } })
    fireEvent.change(screen.getByLabelText('Tags'), { target: { value: 'critical' } })
    fireEvent.keyDown(screen.getByLabelText('Tags'), { key: 'Enter' })

    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))

    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({
          name: 'checkout:started',
          description: 'Starts checkout.',
          tags: ['critical'],
          field_values: [
            { field_definition_id: 'field-variant', value: 'b2' },
            { field_definition_id: 'field-payload', value: '{"source":"cta"}' },
          ],
        }),
        null,
      ),
    )
    expect(onClose).not.toHaveBeenCalled()
    // Retention is the point of this button, and documented as such in
    // website/docs/use/feature-reference.md — a run of similar events is
    // authored by changing one field between saves. Do not "fix" it by
    // resetting the form.
    expect(screen.getByLabelText(/Name/)).toHaveValue('checkout:started')
    expect(screen.getByLabelText('Description')).toHaveValue('Starts checkout.')
    expect(screen.getByLabelText('Variant')).toHaveValue('b2')
    expect(screen.getByLabelText('Payload')).toHaveValue('{"source":"cta"}')
    expect(screen.getByText('critical')).toBeInTheDocument()
  })

  it('says what it created, and stops saying it once the form describes another event', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({ name: 'checkout:started' } as never)
    vi.mocked(scansApi.list).mockResolvedValue([])
    render(
      createElement(EventForm, {
        slug: 'demo',
        eventTypes: [JSON_TEMPLATE_EVENT_TYPE],
        metaFields: [],
        projectVariables: [],
        event: null,
        onClose: vi.fn(),
      }),
      { wrapper },
    )

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))

    // Without this the form looked untouched after a save, which is why a
    // second press read as the obvious next action.
    // The line sits in the sticky save bar's status region.
    const created = await screen.findByText(/Created checkout:started/)
    expect(created.closest('[role="status"]')).not.toBeNull()

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:completed' } })
    expect(screen.queryByText(/Created checkout:started/)).not.toBeInTheDocument()
  })
})

describe('EventForm title', () => {
  it('sends the title, trimmed, beside the name it is never part of', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null)

    const titleInput = screen.getByLabelText('Title')
    expect(titleInput).toHaveAttribute('maxlength', '500')
    expect(titleInput).not.toBeRequired()
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'model:card:tap' } })
    fireEvent.change(titleInput, { target: { value: '  Tap on a model card  ' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))

    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ name: 'model:card:tap', title: 'Tap on a model card' }),
        null,
      ),
    )
  })

  it('prefills the stored title when editing, and sends the change', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    renderForm({ ...EXISTING_EVENT, title: 'Checkout done' } as TEvent)

    expect(screen.getByLabelText('Title')).toHaveValue('Checkout done')
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Checkout completed' } })
    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))

    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        { title: 'Checkout completed' },
        null,
      ),
    )
  })
})


describe('EventForm owner', () => {
  it('offers project members only next to Status and sends the chosen owner', async () => {
    vi.mocked(projectMembersApi.list).mockResolvedValue([
      { user_id: 'u-maya', name: 'Maya R.', email: 'maya@example.com', role: 'editor', added_at: '' },
      { user_id: 'u-priya', name: null, email: 'priya@example.com', role: 'editor', added_at: '' },
    ] as never)
    vi.mocked(usersApi.list).mockResolvedValue([
      { id: 'u-maya', email: 'maya@example.com', name: 'Maya R.', role: 'editor', created_at: '' },
      { id: 'u-priya', email: 'priya@example.com', name: null, role: 'editor', created_at: '' },
      { id: 'u-out', email: 'out@example.com', name: 'Outsider', role: 'editor', created_at: '' },
    ] as never)
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null)

    const owner = screen.getByLabelText('Owner', { exact: false })
    expect(await screen.findByRole('option', { name: 'Maya R.' })).toBeInTheDocument()
    // No name falls back to the email, as the roster does everywhere else.
    expect(screen.getByRole('option', { name: 'priya@example.com' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'Outsider' })).not.toBeInTheDocument()
    fireEvent.change(owner, { target: { value: 'u-priya' } })

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))
    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ owner_id: 'u-priya' }),
        null,
      ),
    )
  })

  it('keeps naming a current owner who left the project, and leaves it alone when saving something else', async () => {
    vi.mocked(projectMembersApi.list).mockResolvedValue([])
    vi.mocked(usersApi.list).mockResolvedValue([
      { id: 'u-gone', email: 'gone@example.com', name: 'Gone G.', role: 'editor', created_at: '' },
    ] as never)
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    renderForm({
      id: 'ev-1',
      event_type_id: EVENT_TYPE.id,
      name: 'checkout:started',
      title: '',
      description: '',
      status: 'draft',
      sunset_at: null,
      owner_id: 'u-gone',
      metric_breakdown_columns: [],
      tags: [],
      field_values: [],
      meta_values: [],
    } as unknown as TEvent)

    expect(await screen.findByRole('option', { name: 'Gone G.' })).toBeInTheDocument()
    expect(screen.getByLabelText('Owner', { exact: false })).toHaveValue('u-gone')
    fireEvent.change(screen.getByLabelText(/^Title/), { target: { value: 'Started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save/ }))

    await waitFor(() => expect(eventsApi.update).toHaveBeenCalled())
    expect(vi.mocked(eventsApi.update).mock.calls[0]?.[2]).toEqual({ title: 'Started' })
  })

  it('sends no owner when none is chosen', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null)

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))
    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ owner_id: null }),
        null,
      ),
    )
  })
})


describe('EventForm accessibility', () => {
  it('has no axe violations on a new event and on an existing one', async () => {
    const { unmount } = renderForm(null)
    await expectNoAxeViolations(document.body)
    unmount()
    renderForm(EXISTING_EVENT)
    await expectNoAxeViolations(document.body)
  })
})

describe('EventForm event-type change', () => {
  const OTHER_TYPE = {
    ...TEMPLATE_EVENT_TYPE,
    id: 'et-2',
    name: 'other',
    display_name: 'Other',
    field_definitions: [
      {
        id: 'field-variant-2',
        event_type_id: 'et-2',
        name: 'variant',
        display_name: 'Variant',
        field_type: 'string',
        is_required: false,
        enum_options: null,
        order: 0,
      },
    ],
  } as unknown as EventType

  it('carries values onto the fields of the same name without asking', () => {
    renderForm(null, { eventTypes: [TEMPLATE_EVENT_TYPE, OTHER_TYPE] })
    fireEvent.change(screen.getByLabelText(/Event type/), { target: { value: 'et-1' } })
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: 'b2' } })

    fireEvent.change(screen.getByLabelText(/Event type/), { target: { value: 'et-2' } })

    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.getByLabelText(/Event type/)).toHaveValue('et-2')
    expect(screen.getByLabelText('Variant')).toHaveValue('b2')
  })

  it('asks before dropping a value the new type has no field for, and keeps it on Cancel', async () => {
    renderForm(null, { eventTypes: [JSON_TEMPLATE_EVENT_TYPE, OTHER_TYPE] })
    fireEvent.change(screen.getByLabelText(/Event type/), { target: { value: 'et-1' } })
    // The raw JSON view: the property grid opens first (F23).
    fireEvent.click(screen.getByRole('button', { name: 'Edit JSON' }))
    fireEvent.change(screen.getByLabelText('Payload'), { target: { value: '{"a":1}' } })

    fireEvent.change(screen.getByLabelText(/Event type/), { target: { value: 'et-2' } })

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/Other has no field for Payload/)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))

    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(screen.getByLabelText(/Event type/)).toHaveValue('et-1')
    expect(screen.getByLabelText('Payload')).toHaveValue('{"a":1}')
  })
})

describe('EventForm required-field validation', () => {
  it('marks every empty required row inline instead of a browser bubble, and names them by Save', async () => {
    const otherType = { ...EVENT_TYPE, id: 'et-2', display_name: 'Other' } as EventType
    const { container } = renderForm(null, { eventTypes: [EVENT_TYPE, otherType] })
    expect(container.querySelector('form')).toHaveAttribute('novalidate')
    // Nothing is flagged while the empty form is being filled in.
    expect(screen.queryByText('Required')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Create event/i }))

    expect(await screen.findAllByText('Required')).toHaveLength(2)
    expect(screen.getByLabelText(/Event type/)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText(/^Name/)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText(/^Name/)).toHaveAccessibleDescription(/Required/)
    expect(screen.getByText('Fill in: Event type, Name')).toBeInTheDocument()
    expect(eventsApi.create).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'checkout:started' } })
    expect(screen.getByLabelText(/^Name/)).not.toHaveAttribute('aria-invalid')
    expect(screen.getByText('Fill in: Event type')).toBeInTheDocument()
  })
})

describe('EventForm hint wiring', () => {
  it('ties a row hint and a consequential notice to the control', () => {
    renderForm(
      {
        ...EDIT_EVENT,
        field_values: [{ field_definition_id: 'field-product-id', value: 'prod_monthly', is_authored: false }],
      } as unknown as TEvent,
      { eventTypes: [EDIT_EVENT_TYPE] },
    )
    expect(screen.getByLabelText('Title')).toHaveAccessibleDescription(
      /Never part of the name a scan matches on/,
    )

    const productId = screen.getByLabelText(/Product ID/)
    fireEvent.change(productId, { target: { value: 'prod_annual' } })
    expect(productId).toHaveAccessibleDescription(/Saving this stops scans from updating the field/)
  })

  it('does not read the required star aloud; the control says it is required', () => {
    const { container } = renderForm(null)
    // The star sits beside the label, outside its text, so the accessible
    // name stays "Name".
    const star = container.querySelector('label[for="form-name"] + [aria-hidden="true"]')
    expect(star).toHaveTextContent('*')
    expect(star).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByLabelText(/^Name/)).toBeRequired()
  })
})

describe('EventForm duplicate names without a scan rule', () => {
  it('holds Create after "Save and add another" until the name changes', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue(
      { id: 'ev-new', name: 'checkout:started', event_type_id: 'et-1' } as never,
    )
    renderForm(null)

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))
    await waitFor(() => expect(eventsApi.create).toHaveBeenCalledTimes(1))

    // An unchanged second press made a byte-identical second event.
    expect(await screen.findByText(/has just created “checkout:started”/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Create event/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Save and add another/i })).toBeDisabled()

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:completed' } })
    expect(screen.queryByText(/has just created/)).toBeNull()
    expect(screen.getByRole('button', { name: /Create event/i })).not.toBeDisabled()
  })

  it('warns about a namesake of this type, and still lets the author create it', async () => {
    vi.mocked(eventsApi.byNames).mockResolvedValue({
      items: [{ identity: 'checkout:started', event_id: 'ev-9', name: 'checkout:started', source_name: null }],
    } as never)
    renderForm(null)

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })

    // The backend allows namesakes on a type no scan rule governs, so this is
    // advice, not a refusal.
    expect(
      await screen.findByText(/already named “checkout:started”/, undefined, { timeout: 3000 }),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'open it' })).toHaveAttribute(
      'href',
      '/p/demo/monitoring/event/ev-9',
    )
    expect(screen.getByRole('button', { name: /Create event/i })).not.toBeDisabled()
  })
})

describe('EventForm card subtitles', () => {
  const OWNER_TEAM: MetaFieldDefinition = {
    id: 'mf-team',
    project_id: 'project-1',
    name: 'team',
    display_name: 'Owner team',
    field_type: 'string',
    is_required: false,
    enum_options: null,
    default_value: null,
    link_template: null,
    order: 0,
    sensitivity: 'none',
  }

  it('says what each card holds and links to where it is defined', () => {
    renderForm(null, { eventTypes: [TEMPLATE_EVENT_TYPE], metaFields: [OWNER_TEAM] })

    expect(screen.getByText(/Tags are labels for finding events/)).toBeInTheDocument()
    expect(screen.getByText(/scans match the event on these/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Checkout' })).toHaveAttribute(
      'href',
      '/p/demo/event-types/et-1',
    )
    expect(screen.getByText(/Project-wide attributes for people, not scans/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Manage meta fields' })).toHaveAttribute(
      'href',
      '/p/demo/meta-fields',
    )
  })
})

