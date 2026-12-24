import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MutationCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { toast } from 'sonner'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { metaFieldsApi } from '@/api/metaFields'
import { surfaceMutationError } from '@/lib/errorFeedback'
import type { MetaFieldDefinition } from '@/types'

import { MetaFieldsTab } from './MetaFieldsTab'

vi.mock('@/api/metaFields', () => ({
  metaFieldsApi: { list: vi.fn(), create: vi.fn(), update: vi.fn(), usage: vi.fn(), del: vi.fn() },
}))

function metaField(over: Partial<MetaFieldDefinition> = {}): MetaFieldDefinition {
  return {
    id: 'mf-1',
    name: 'team',
    display_name: 'Team',
    field_type: 'enum',
    is_required: false,
    allow_multiple: false,
    enum_options: ['web'],
    default_value: null,
    link_template: null,
    order: 0,
    sensitivity: 'none',
    ...over,
  } as MetaFieldDefinition
}

function renderTab(fields: MetaFieldDefinition[] = [metaField()]) {
  vi.mocked(metaFieldsApi.list).mockResolvedValue(fields)
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
    mutationCache: new MutationCache({ onError: surfaceMutationError }),
  })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <MetaFieldsTab slug="demo" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openEdit(name = 'Team') {
  fireEvent.click(await screen.findByRole('button', { name: `Edit ${name}` }))
  return screen.findByRole('dialog')
}

function openCreate() {
  fireEvent.click(screen.getByRole('button', { name: /New meta field/i }))
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'team' } })
  fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Team' } })
}

afterEach(() => {
  vi.clearAllMocks()
  vi.restoreAllMocks()
})

describe('MetaFieldsTab — the edit dialog', () => {
  it.each(['', '   '])('does not save a display name of %j', async (value) => {
    renderTab()
    const dialog = await openEdit()
    const input = within(dialog).getByLabelText('Display name')
    fireEvent.change(input, { target: { value } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(input).toHaveAccessibleDescription('Required')
    expect(metaFieldsApi.update).not.toHaveBeenCalled()
  })

  it('does not show one field’s refused save on another', async () => {
    vi.mocked(metaFieldsApi.update).mockRejectedValue(new Error('Update refused'))
    renderTab([metaField(), metaField({ id: 'mf-2', name: 'owner', display_name: 'Owner' })])
    let dialog = await openEdit()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await within(dialog).findByText('Update refused')).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    dialog = await openEdit('Owner')
    expect(within(dialog).queryByText('Update refused')).not.toBeInTheDocument()
  })
})

describe('MetaFieldsTab — an option typed but not added', () => {
  it('is saved with a new field', async () => {
    vi.mocked(metaFieldsApi.create).mockResolvedValue(metaField({ id: 'mf-new' }))
    renderTab([])
    openCreate()
    fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'enum' } })
    fireEvent.change(screen.getByLabelText('Enum options'), { target: { value: ' ios ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create meta field' }))

    await waitFor(() =>
      expect(metaFieldsApi.create).toHaveBeenCalledWith(
        'demo',
        expect.objectContaining({ enum_options: ['ios'] }),
        null,
      ),
    )
  })

  it('is saved with an edited field', async () => {
    vi.mocked(metaFieldsApi.update).mockResolvedValue(metaField({ enum_options: ['web', 'ios'] }))
    renderTab()
    const dialog = await openEdit()
    fireEvent.change(within(dialog).getByLabelText('Enum options'), { target: { value: 'ios' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(metaFieldsApi.update).toHaveBeenCalledWith(
        'demo',
        'mf-1',
        expect.objectContaining({ enum_options: ['web', 'ios'] }),
        null,
      ),
    )
  })
})

describe('MetaFieldsTab — a save still in flight', () => {
  it.each(['create', 'update'] as const)('keeps the %s dialog open for its refusal', async (kind) => {
    let refuse: (error: Error) => void = () => {}
    vi.mocked(metaFieldsApi[kind]).mockImplementation(
      () => new Promise((_resolve, reject) => { refuse = reject }),
    )
    renderTab()
    if (kind === 'create') {
      openCreate()
      fireEvent.click(screen.getByRole('button', { name: 'Create meta field' }))
    } else {
      const dialog = await openEdit()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    }
    await waitFor(() => expect(metaFieldsApi[kind]).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled())

    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()

    await act(async () => { refuse(new Error('Refused')) })
    expect(await within(screen.getByRole('dialog')).findByText('Refused')).toBeInTheDocument()
  })
})

describe('MetaFieldsTab — a refused write is said once', () => {
  it.each(['create', 'update'] as const)('reports a refused %s in the dialog only', async (kind) => {
    const toastError = vi.spyOn(toast, 'error')
    vi.mocked(metaFieldsApi[kind]).mockRejectedValue(new Error('Refused'))
    renderTab()
    if (kind === 'create') {
      openCreate()
      fireEvent.click(screen.getByRole('button', { name: 'Create meta field' }))
    } else {
      const dialog = await openEdit()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    }

    expect(await screen.findByText('Refused')).toBeInTheDocument()
    expect(toastError).not.toHaveBeenCalled()
  })
})
