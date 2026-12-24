import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MutationObserver, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { eventsApi } from '@/api/events'
import { variableOverridesApi, type VariableEventOverride } from '@/api/variableOverrides'
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog'
import type { Variable } from '@/types'
import { propertyWriteScope } from './propertyWriteScope'
import { VariableOverridesSection } from './VariableOverridesSection'

vi.mock('@/api/variableOverrides', () => ({
  variableOverridesApi: { list: vi.fn(), upsert: vi.fn(), clearValues: vi.fn(), del: vi.fn() },
}))
vi.mock('@/api/events', () => ({ eventsApi: { list: vi.fn() } }))

const VARIABLE: Variable = {
  id: 'var-1',
  project_id: 'project-1',
  name: 'variant',
  source_name: null,
  variable_type: 'string',
  allowed_values: ['a'],
  bindings: [],
  description: '',
}

function entry(event_id: string, event_name: string, values: string[] | null): VariableEventOverride {
  return { id: `ov-${event_id}`, variable_id: 'var-1', event_id, event_name, values, required: false }
}

const HOME = entry('ev-1', 'home', ['x1', 'x2'])
const CART = entry('ev-2', 'cart', ['y1'])
// On the property list, but with no values of its own.
const LISTED = entry('ev-3', 'search', null)

function renderSection(canWrite = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <VariableOverridesSection
        slug="demo"
        branchId={null}
        variable={VARIABLE}
        variableType="string"
        canWrite={canWrite}
        note="Save override applies it at once."
      />
    </QueryClientProvider>,
  )
  return client
}

async function openPicker() {
  const select = await screen.findByLabelText('Override event')
  act(() => select.focus())
  await screen.findByRole('option', { name: 'checkout' })
  return select
}

const pick = (value: string) =>
  fireEvent.change(screen.getByLabelText('Override event'), { target: { value } })

function addValue(value: string) {
  const input = screen.getByLabelText('Add override value')
  fireEvent.change(input, { target: { value } })
  fireEvent.keyDown(input, { key: 'Enter' })
}

const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save override' }))
/** The values in the editor; the list above it has no remove buttons. */
const editorValues = () =>
  screen.queryAllByRole('button', { name: /^Remove / }).map((button) => button.getAttribute('aria-label')!.slice(7))

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(variableOverridesApi.list).mockResolvedValue([HOME, CART, LISTED])
  vi.mocked(variableOverridesApi.upsert).mockImplementation(async (_slug, _variable, eventId, values) =>
    entry(eventId, 'saved', values),
  )
  vi.mocked(eventsApi.list).mockResolvedValue({
    items: [
      { id: 'ev-1', name: 'home' },
      { id: 'ev-2', name: 'cart' },
      { id: 'ev-3', name: 'search' },
      { id: 'ev-4', name: 'checkout' },
    ] as never,
    total: 4,
  })
})

describe('the values editor', () => {
  it.each([
    ['its own override', 'ev-1', ['x1', 'x2']],
    ['a list entry without values', 'ev-3', []],
    ['no entry at all', 'ev-4', []],
  ])('starts from what the picked event has: %s', async (_name, eventId, stored) => {
    renderSection()
    await openPicker()
    expect(screen.queryByLabelText('Add override value')).not.toBeInTheDocument()
    pick(eventId)
    expect(editorValues()).toEqual(stored)

    addValue('new')
    save()
    await waitFor(() =>
      expect(variableOverridesApi.upsert).toHaveBeenCalledWith('demo', 'var-1', eventId, [...stored, 'new'], null),
    )
    await waitFor(() => expect(screen.queryByLabelText('Add override value')).not.toBeInTheDocument())
  })

  it('never carries one event\'s values over to another', async () => {
    renderSection()
    await openPicker()
    fireEvent.click(screen.getByRole('button', { name: 'Edit override for home' }))
    expect(editorValues()).toEqual(['x1', 'x2'])
    pick('ev-2')
    expect(editorValues()).toEqual(['y1'])
    pick('ev-4')
    expect(editorValues()).toEqual([])
  })

  it.each([
    ['the select', () => pick('ev-2')],
    ['another row\'s Edit', () => fireEvent.click(screen.getByRole('button', { name: 'Edit override for cart' }))],
  ])('asks before %s drops edited values', async (_name, switchEvent) => {
    renderSection()
    await openPicker()
    pick('ev-1')
    addValue('new')

    switchEvent()
    fireEvent.click(await screen.findByRole('button', { name: 'Keep editing' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(screen.getByLabelText('Override event')).toHaveValue('ev-1')
    expect(editorValues()).toEqual(['x1', 'x2', 'new'])

    switchEvent()
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(editorValues()).toEqual(['y1']))
  })

  it('asks before it saves an override with no values', async () => {
    renderSection()
    await openPicker()
    pick('ev-4')
    save()
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('checkout would stop using the documented list')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(variableOverridesApi.upsert).not.toHaveBeenCalled()

    save()
    fireEvent.click(await screen.findByRole('button', { name: 'Save without values' }))
    await waitFor(() =>
      expect(variableOverridesApi.upsert).toHaveBeenCalledWith('demo', 'var-1', 'ev-4', [], null),
    )
  })

  it('takes in a value accepted elsewhere while the list is being edited', async () => {
    const client = renderSection()
    await openPicker()
    pick('ev-1')
    addValue('mine')
    vi.mocked(variableOverridesApi.list).mockResolvedValue([{ ...HOME, values: ['x1', 'x2', 'accepted'] }, CART])
    await act(() => client.invalidateQueries())
    await waitFor(() => expect(editorValues()).toEqual(['x1', 'x2', 'accepted', 'mine']))
  })

  it.each([
    ['adds to the override', 'ev-1', ['x1', 'x2', 'accepted'], ['x1', 'x2', 'accepted', 'mine']],
    ['created an override', 'ev-4', ['a', 'accepted'], ['a', 'accepted', 'mine']],
  ])('keeps a value whose acceptance, still running at Save, %s', async (_name, eventId, stored, expected) => {
    const client = renderSection()
    await openPicker()
    let finishAccept: () => void = () => {}
    const accept = new MutationObserver(client, {
      scope: propertyWriteScope('demo', null),
      mutationFn: () => new Promise<void>(resolve => { finishAccept = resolve }),
    })
    void accept.mutate()
    pick(eventId)
    addValue('mine')
    save()
    await act(async () => {})
    expect(variableOverridesApi.upsert).not.toHaveBeenCalled()

    // The section has not refetched: only the save itself can see the value.
    vi.mocked(variableOverridesApi.list).mockResolvedValue([entry(eventId, 'event', stored), CART])
    await act(async () => finishAccept())
    await waitFor(() =>
      expect(variableOverridesApi.upsert).toHaveBeenCalledWith('demo', 'var-1', eventId, expected, null),
    )
  })

  it('saves the list as shown when the stored override is gone', async () => {
    renderSection()
    await openPicker()
    pick('ev-1')
    addValue('mine')
    vi.mocked(variableOverridesApi.list).mockResolvedValue([{ ...HOME, values: null }, CART])
    save()
    await waitFor(() =>
      expect(variableOverridesApi.upsert).toHaveBeenCalledWith('demo', 'var-1', 'ev-1', ['x1', 'x2', 'mine'], null),
    )
  })

  it('saves nothing when the stored list cannot be read', async () => {
    renderSection()
    await openPicker()
    pick('ev-1')
    addValue('mine')
    vi.mocked(variableOverridesApi.list).mockRejectedValue(new Error('timed out'))
    save()
    expect(await screen.findByRole('alert')).toHaveTextContent('timed out')
    expect(variableOverridesApi.upsert).not.toHaveBeenCalled()
    expect(editorValues()).toEqual(['x1', 'x2', 'mine'])
  })
})

describe('inside a dialog', () => {
  it('asks before closing the dialog drops edited values, and not when there are none', async () => {
    const onOpenChange = vi.fn()
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Dialog open onOpenChange={onOpenChange}>
          <DialogContent aria-describedby={undefined}>
            <DialogTitle>Edit</DialogTitle>
            <VariableOverridesSection
              slug="demo"
              branchId={null}
              variable={VARIABLE}
              variableType="string"
              canWrite
              note=""
            />
          </DialogContent>
        </Dialog>
      </QueryClientProvider>,
    )
    const close = () => fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Edit override for home' }))
    close()
    expect(onOpenChange).toHaveBeenCalledTimes(1)

    addValue('new')
    close()
    fireEvent.click(await screen.findByRole('button', { name: 'Keep editing' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(onOpenChange).toHaveBeenCalledTimes(1)
    expect(editorValues()).toEqual(['x1', 'x2', 'new'])

    close()
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledTimes(2))
  })
})

describe('before the overrides are loaded', () => {
  const NONE = /No overrides: every event uses the documented list/

  it.each([['a viewer', false], ['an editor', true]])('tells %s it is loading', (_who, canWrite) => {
    vi.mocked(variableOverridesApi.list).mockReturnValue(new Promise(() => {}))
    renderSection(canWrite)
    expect(screen.getByText('Loading overrides…')).toBeInTheDocument()
    expect(screen.queryByText(NONE)).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Override event')).not.toBeInTheDocument()
  })

  it.each([['a viewer', false], ['an editor', true]])('tells %s the load failed, with Retry', async (_who, canWrite) => {
    vi.mocked(variableOverridesApi.list).mockRejectedValueOnce(new Error('timed out'))
    renderSection(canWrite)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent("Couldn't load the overrides")
    expect(screen.queryByText(NONE)).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Override event')).not.toBeInTheDocument()

    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('home')).toBeInTheDocument()
  })

  it('says there are none once the answer holds no values of its own', async () => {
    vi.mocked(variableOverridesApi.list).mockResolvedValue([LISTED])
    renderSection(false)
    expect(await screen.findByText(NONE)).toBeInTheDocument()
  })
})
