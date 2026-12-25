import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Event as TEvent, EventType, MetaFieldDefinition, Variable } from '@/types'
import { eventsApi } from '@/api/events'
import { scansApi } from '@/api/scans'
import { toast } from 'sonner'
import {
  EDIT_EVENT,
  EDIT_EVENT_TYPE,
  EVENT_TYPE,
  EXISTING_EVENT,
  JSON_TEMPLATE_EVENT_TYPE,
  KEYS_FIELD,
  PRODUCT_ID_VARIABLE,
  TEMPLATE_EVENT_TYPE,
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

const JSON_PRODUCT_ID_EVENT_TYPE = {
  ...EVENT_TYPE,
  field_definitions: [
    {
      id: 'field-json-product-id',
      event_type_id: 'et-1',
      name: 'product_id',
      display_name: 'Product ID',
      field_type: 'json',
      is_required: false,
      enum_options: null,
      order: 0,
    },
  ],
} as unknown as EventType

const TEMPLATE_VARIABLE: Variable = {
  id: 'var-1',
  project_id: 'project-1',
  name: 'variant',
  source_name: 'legacy.variant',
  variable_type: 'string',
  description: 'Experiment variant',
  allowed_values: ['control', 'treatment', 'holdout', 'overflow'],
  bindings: ['payload.variant'],
}

describe('EventForm template authoring', () => {
  it('does not constrain an uncoached JSON field merely because it is named product_id', () => {
    renderForm(null, { eventTypes: [JSON_PRODUCT_ID_EVENT_TYPE] })

    expect(
      screen.getByLabelText('Product ID').closest('[class~="max-w-[320px]"]'),
    ).toBeNull()
  })

  it('shows rich ${ suggestions, inline unknown-token warnings, and copyable documented values', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    renderForm(null, {
      eventTypes: [TEMPLATE_EVENT_TYPE],
      projectVariables: [TEMPLATE_VARIABLE],
    })

    const input = screen.getByLabelText('Variant')
    fireEvent.change(input, { target: { value: '${' } })

    const selectedSuggestion = screen.getByRole('option', { name: /\$\{variant\}/ })
    expect(selectedSuggestion).toBeInTheDocument()
    // The highlight is the option's selected state, on the neutral hover
    // surface, not a brand-coloured text class.
    expect(selectedSuggestion).toHaveAttribute('aria-selected', 'true')
    expect(within(selectedSuggestion).getByText('${variant}')).toBeInTheDocument()
    const description = within(selectedSuggestion).getByText('Experiment variant')
    expect(description.parentElement).toHaveClass('min-w-0', 'flex-1', 'overflow-hidden')
    expect(description).toHaveClass('w-full', 'truncate')
    expect(within(selectedSuggestion).getByText('payload.variant')).toHaveClass(
      'w-full',
      'truncate',
    )
    // All four: cutting at three read as the whole list.
    expect(within(selectedSuggestion).getByText('control · treatment · holdout · overflow')).toHaveClass(
      'w-full',
      'truncate',
    )

    fireEvent.change(input, { target: { value: '${missing}' } })
    expect(screen.getByText('Unknown property token: ${missing}')).toBeInTheDocument()

    fireEvent.change(input, { target: { value: '${variant}' } })
    const copyChip = screen.getByRole('button', { name: 'Copy documented value control' })
    fireEvent.click(copyChip)
    expect(writeText).toHaveBeenCalledWith('control')
    // Reported through a toast, like the spec card's copy buttons.
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Copied control'))
    expect(input).toHaveValue('${variant}')
  })

  it('says so when the clipboard refuses, instead of claiming a copy', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
    })
    renderForm(null, {
      eventTypes: [TEMPLATE_EVENT_TYPE],
      projectVariables: [TEMPLATE_VARIABLE],
    })
    fireEvent.change(screen.getByLabelText('Variant'), { target: { value: '${variant}' } })
    fireEvent.click(screen.getByRole('button', { name: 'Copy documented value control' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not copy control'))
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.queryByText(/Copied control/)).toBeNull()
  })
})

describe('EventForm meta field link template', () => {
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

  it('asks for the key with the link it will open, in the reader\'s own template', () => {
    renderForm(null, { metaFields: [JIRA_FIELD] })

    // "Uses link template with ${value}" named a mechanism; production held
    // whole addresses where keys were meant.
    expect(screen.getByText(/Enter the key/)).toHaveTextContent(
      'Enter the key, e.g. PROJ-1234 — opens https://jira.example/browse/PROJ-1234',
    )
  })

  it('says nothing about a template with no ${value} to fill', () => {
    // No `$`, so no link ever resolves; "Uses link template with ${value}."
    // named a mechanism that was not even working.
    renderForm(null, { metaFields: [{ ...JIRA_FIELD, link_template: 'https://jira.example/{value}' }] })

    expect(screen.getByLabelText('Jira')).toBeInTheDocument()
    expect(screen.queryByText(/link template/i)).toBeNull()
    expect(screen.queryByText(/Enter the key/)).toBeNull()
  })

  it('keeps only the key when the whole address is pasted', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null, { metaFields: [JIRA_FIELD] })

    const jira = screen.getByLabelText('Jira')
    fireEvent.change(jira, { target: { value: 'https://jira.example/browse/PROJ-4770' } })
    expect(jira).toHaveValue('PROJ-4770')

    // A bare key, or an address from elsewhere, is stored as typed.
    fireEvent.change(jira, { target: { value: 'https://other.example/PROJ-1' } })
    expect(jira).toHaveValue('https://other.example/PROJ-1')
    fireEvent.change(jira, { target: { value: 'PROJ-4770' } })

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))
    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({
          meta_values: [{ meta_field_definition_id: 'mf-jira', value: 'PROJ-4770' }],
        }),
        null,
      ),
    )
  })
})


describe('EventForm field breakdown link', () => {
  it('links a field the event already splits by to the Breakdowns tab', () => {
    const splitting = {
      ...EDIT_EVENT,
      metric_breakdown_columns: ['product_id'],
    } as unknown as TEvent
    renderForm(splitting, { eventTypes: [EDIT_EVENT_TYPE] })

    expect(screen.getByRole('link', { name: 'See every value this field takes' })).toHaveAttribute(
      'href',
      '/p/demo/monitoring/event/ev-1?tab=breakdowns&column=product_id',
    )
  })

  it('takes the reader to the breakdown toggle instead of toggling from afar', () => {
    renderForm(EDIT_EVENT, { eventTypes: [EDIT_EVENT_TYPE] })

    fireEvent.click(screen.getByRole('button', { name: 'Split volume by this field' }))

    // The one switch is the chip in the Metric breakdowns row: the line under
    // the field brings it into view and leaves it as it was.
    const chip = screen.getByRole('button', { name: 'product_id', pressed: false })
    expect(chip).toHaveFocus()
  })

  it('says a field is split once its chip is on, and that the data is not there yet', () => {
    renderForm(EDIT_EVENT, { eventTypes: [EDIT_EVENT_TYPE] })

    fireEvent.click(screen.getByRole('button', { name: 'product_id', pressed: false }))

    // Not a link: the column was added in this session, so there are no
    // collected rows behind it and the tab would open on an empty chart.
    expect(screen.queryByRole('link', { name: /every value/ })).not.toBeInTheDocument()
    expect(screen.getByText(/collection starts splitting by/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Split by this field' }))
    // A status that points at the toggle, not a second switch.
    expect(screen.getByRole('button', { name: 'product_id', pressed: true })).toHaveFocus()
  })

  it('offers nothing on an event that does not exist yet', () => {
    renderForm(null, { eventTypes: [EDIT_EVENT_TYPE] })
    expect(
      screen.queryByRole('button', { name: 'Split volume by this field' }),
    ).not.toBeInTheDocument()
  })

  it('offers nothing for a JSON field, which is no warehouse column', () => {
    const jsonType = {
      ...EDIT_EVENT_TYPE,
      field_definitions: [{ ...EDIT_EVENT_TYPE.field_definitions[0], field_type: 'json' }],
    } as unknown as EventType
    renderForm(EDIT_EVENT, { eventTypes: [jsonType] })
    expect(
      screen.queryByRole('button', { name: 'Split volume by this field' }),
    ).not.toBeInTheDocument()
  })
})

describe('EventForm multi-value meta field', () => {
  it('sends every key entered, each as its own value', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null, { metaFields: [KEYS_FIELD] })

    const input = screen.getByLabelText('Add Jira keys')
    fireEvent.change(input, { target: { value: 'PROJ-1' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    fireEvent.change(input, { target: { value: 'PROJ-2' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    fireEvent.click(screen.getByRole('button', { name: /Save and add another/i }))
    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({
          meta_values: [
            { meta_field_definition_id: 'mf-keys', value: 'PROJ-1' },
            { meta_field_definition_id: 'mf-keys', value: 'PROJ-2' },
          ],
        }),
        null,
      ),
    )
  })

  it('keeps only the key when a whole address is pasted into a chip', () => {
    renderForm(null, { metaFields: [KEYS_FIELD] })

    const input = screen.getByLabelText('Add Jira keys')
    fireEvent.change(input, { target: { value: 'https://jira.example/browse/PROJ-4770' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    expect(screen.getByRole('button', { name: 'Remove PROJ-4770' })).toBeInTheDocument()
  })

  it('prefills every stored value when editing', () => {
    renderForm({
      ...EXISTING_EVENT,
      meta_values: [
        { id: 'mv-1', meta_field_definition_id: 'mf-keys', value: 'PROJ-1' },
        { id: 'mv-2', meta_field_definition_id: 'mf-keys', value: 'PROJ-2' },
      ],
    } as unknown as TEvent, { metaFields: [KEYS_FIELD] })

    expect(screen.getByRole('button', { name: 'Remove PROJ-1' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove PROJ-2' })).toBeInTheDocument()
  })

  it('submits only the value it shows once the field is single-valued again', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    // The admin turned Allow multiple off; the two stored values stayed. The
    // form renders one input, so saving must not send a second value the
    // server would refuse — the event would otherwise be unsaveable.
    const stored = {
      ...EXISTING_EVENT,
      meta_values: [
        { id: 'mv-1', meta_field_definition_id: 'mf-keys', value: 'PROJ-1' },
        { id: 'mv-2', meta_field_definition_id: 'mf-keys', value: 'PROJ-2' },
      ],
    } as unknown as TEvent
    vi.mocked(eventsApi.get).mockResolvedValue(stored)
    renderForm(stored, { metaFields: [{ ...KEYS_FIELD, allow_multiple: false }] })

    expect(screen.getByLabelText('Jira keys')).toHaveValue('PROJ-1')
    fireEvent.change(screen.getByLabelText('Jira keys'), { target: { value: 'PROJ-9' } })
    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))
    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        expect.objectContaining({
          meta_values: [{ meta_field_definition_id: 'mf-keys', value: 'PROJ-9' }],
        }),
        null,
      ),
    )
  })
})

describe('EventForm JSON validity gate', () => {
  it('refuses Save while a JSON field is malformed, and names the row', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null, { eventTypes: [JSON_TEMPLATE_EVENT_TYPE] })

    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:started' } })
    // The raw JSON view: the property grid opens first (F23).
    fireEvent.click(screen.getByRole('button', { name: 'Edit JSON' }))
    fireEvent.change(screen.getByLabelText('Payload'), { target: { value: '{"a":' } })

    expect(screen.getByText('Fix the JSON in: Payload')).toBeInTheDocument()
    const save = screen.getByRole('button', { name: /Create event/i })
    expect(save).toBeDisabled()
    fireEvent.click(save)
    expect(eventsApi.create).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('Payload'), { target: { value: '{"a":1}' } })
    expect(screen.queryByText(/Fix the JSON in/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Create event/i })).not.toBeDisabled()
  })

  it('blocks a stored value nobody has touched', () => {
    // Seven backend paths write a field value without normalizing it, so an
    // event can arrive holding JSON the server would refuse. A gate reading
    // JsonEditor's own error state would pass this: the editor only validates
    // what is TYPED.
    renderForm(
      {
        ...EXISTING_EVENT,
        event_type_id: 'et-1',
        field_values: [{ field_definition_id: 'field-payload', value: '{oops' }],
      } as unknown as TEvent,
      { eventTypes: [JSON_TEMPLATE_EVENT_TYPE] },
    )

    expect(screen.getByText('Fix the JSON in: Payload')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save event/i })).toBeDisabled()
  })

  it.each([
    ['renamed onto another key', 'Key of b', 'a'],
    ['left without a name', 'Key of b', ''],
    ['repeated inside a nested value', 'Value of b', '{"x":1,"x":2}'],
  ])('refuses Save for a grid key %s', (_case, control, typed) => {
    renderForm(
      {
        ...EXISTING_EVENT,
        field_values: [{ field_definition_id: 'field-payload', value: '{"a":1,"b":2}' }],
      } as unknown as TEvent,
      { eventTypes: [JSON_TEMPLATE_EVENT_TYPE] },
    )
    expect(screen.getByRole('button', { name: /Save event/i })).toBeEnabled()

    fireEvent.change(screen.getByLabelText(control), { target: { value: typed } })
    expect(screen.getByText('Fix the JSON in: Payload')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save event/i })).toBeDisabled()
  })

  it('does not block an event over a repeated key it was stored with', () => {
    renderForm(
      {
        ...EXISTING_EVENT,
        field_values: [{ field_definition_id: 'field-payload', value: '{"a":1,"a":2}' }],
      } as unknown as TEvent,
      { eventTypes: [JSON_TEMPLATE_EVENT_TYPE] },
    )
    expect(screen.getByText(/“a” is a key twice/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save event/i })).toBeEnabled()
  })

  it('lets a template through — the client must never be stricter than the server', () => {
    renderForm(null, { eventTypes: [JSON_TEMPLATE_EVENT_TYPE] })

    fireEvent.change(screen.getByLabelText('Payload'), {
      target: { value: '{"screen": "${screen}"}' },
    })

    expect(screen.queryByText(/Fix the JSON in/)).not.toBeInTheDocument()
  })
})



const NUMBER_EVENT_TYPE = {
  ...EVENT_TYPE,
  field_definitions: [
    {
      id: 'field-price',
      event_type_id: 'et-1',
      name: 'price',
      display_name: 'Price',
      field_type: 'number',
      is_required: false,
      enum_options: null,
      order: 0,
    },
  ],
} as unknown as EventType

const PRICE_VARIABLE: Variable = {
  ...PRODUCT_ID_VARIABLE,
  id: 'var-price',
  name: 'price',
  source_name: 'price',
  description: 'Price paid',
}

describe('EventForm templated number fields', () => {
  it('shows a stored ${variable} in a number field and saves the rest of the event without it', async () => {
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    renderForm(
      {
        ...EXISTING_EVENT,
        field_values: [{ field_definition_id: 'field-price', value: '${price}' }],
      } as unknown as TEvent,
      { eventTypes: [NUMBER_EVENT_TYPE], projectVariables: [PRICE_VARIABLE] },
    )

    // A native number input sanitised the token to an empty display.
    const input = screen.getByLabelText('Price')
    expect(input).toHaveValue('${price}')
    expect(input).toHaveAttribute('inputmode', 'decimal')
    expect(input).toHaveAttribute('role', 'combobox')

    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Paid' } })
    fireEvent.click(screen.getByRole('button', { name: /Save event/i }))
    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        { title: 'Paid' },
        null,
      ),
    )
  })

  it('opens the property autocomplete on a number field', () => {
    renderForm(null, { eventTypes: [NUMBER_EVENT_TYPE], projectVariables: [PRICE_VARIABLE] })
    fireEvent.change(screen.getByLabelText('Price'), { target: { value: '${' } })
    expect(screen.getByRole('option', { name: /\$\{price\}/ })).toBeInTheDocument()
  })

  it('takes a plain number, and refuses text that is neither a number nor a token', () => {
    renderForm(null, { eventTypes: [NUMBER_EVENT_TYPE] })
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:paid' } })
    const input = screen.getByLabelText('Price')

    fireEvent.change(input, { target: { value: '12.5' } })
    expect(input).not.toHaveAttribute('aria-invalid')
    expect(screen.getByRole('button', { name: /Create event/i })).not.toBeDisabled()

    fireEvent.change(input, { target: { value: 'twelve' } })
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(input).toHaveAccessibleDescription(/Enter a number or a \$\{variable\} token/)
    expect(screen.getByRole('button', { name: /Create event/i })).toBeDisabled()
    // Beside Save, in the save bar, in the blocking (red) tone.
    expect(screen.getByText('Enter a number or a property in: Price')).toBeInTheDocument()
  })

  it('does not hold the event hostage to a stored value that is not a number', async () => {
    // The backend does not validate number values, so a scan can store `N/A`.
    // Rewriting it would freeze the field against scans; editing the rest of the
    // event must not require that.
    vi.mocked(eventsApi.update).mockResolvedValue({} as never)
    renderForm(
      {
        ...EXISTING_EVENT,
        field_values: [{ field_definition_id: 'field-price', value: 'N/A', is_authored: false }],
      } as unknown as TEvent,
      { eventTypes: [NUMBER_EVENT_TYPE] },
    )

    expect(screen.getByLabelText('Price')).toHaveAttribute('aria-invalid', 'true')
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Paid' } })
    const save = screen.getByRole('button', { name: /Save event/i })
    expect(save).not.toBeDisabled()
    fireEvent.click(save)
    await waitFor(() =>
      expect(eventsApi.update).toHaveBeenCalledWith(
        'demo',
        'ev-1',
        { title: 'Paid' },
        null,
      ),
    )

    // A new value the author types is still held to a number or a token.
    fireEvent.change(screen.getByLabelText('Price'), { target: { value: 'twelve' } })
    expect(screen.getByRole('button', { name: /Save event/i })).toBeDisabled()
  })

  it('takes a decimal comma from a comma-locale keyboard and sends a point', async () => {
    vi.mocked(eventsApi.create).mockResolvedValue({} as never)
    renderForm(null, { eventTypes: [NUMBER_EVENT_TYPE] })
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'checkout:paid' } })
    const input = screen.getByLabelText('Price')

    fireEvent.change(input, { target: { value: '1,5' } })
    expect(input).not.toHaveAttribute('aria-invalid')
    const create = screen.getByRole('button', { name: /Create event/i })
    expect(create).not.toBeDisabled()
    fireEvent.click(create)
    await waitFor(() =>
      expect(eventsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({
          field_values: [{ field_definition_id: 'field-price', value: '1.5' }],
        }),
        null,
      ),
    )
  })
})

