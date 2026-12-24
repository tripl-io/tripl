import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation, useParams } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '@/components/auth-context'
import { eventsApi } from '@/api/events'
import { variablesApi } from '@/api/variables'
import { propertyEntriesApi, type PropertyEventEntry } from '@/api/propertyEntries'
import { requestPageLeave } from '@/hooks/useUnsavedChangesGuard'
import { variableDriftsApi, type VariableValueDrift } from '@/api/variableDrifts'
import { variableOverridesApi } from '@/api/variableOverrides'
import type { Variable } from '@/types'
import { VariableDetailPage } from './VariableDetailPage'
import { variableDetailPath, variableListPath } from './variableDetailPath'
import { personaAuth, type Persona } from '@/test/persona'
import { PersonaProject } from '@/test/PersonaProject'

vi.mock('@/api/variables', () => ({
  variablesApi: {
    list: vi.fn(),
    update: vi.fn(),
    values: vi.fn(),
    clearValues: vi.fn(),
  },
}))

vi.mock('@/api/variableDrifts', () => ({
  variableDriftsApi: { list: vi.fn(), action: vi.fn() },
}))

vi.mock('@/api/variableOverrides', () => ({
  variableOverridesApi: { list: vi.fn(), upsert: vi.fn(), clearValues: vi.fn(), del: vi.fn() },
}))

vi.mock('@/api/propertyEntries', () => ({
  PROPERTY_BULK_EVENT_LIMIT: 5000,
  propertyEntriesApi: { forProperty: vi.fn(), bulkSet: vi.fn(), bulkRemove: vi.fn() },
}))

vi.mock('@/api/events', () => ({
  eventsApi: { list: vi.fn() },
}))

// The Notes card (F24) asks which docs link to the variable.
vi.mock('@/api/docs', () => ({
  docsApi: {
    backlinks: vi.fn(() => Promise.resolve({ kind: 'variable', name: '', qualifier: null, items: [] })),
  },
}))

function makeVariable(overrides: Partial<Variable> & { id: string; name: string }): Variable {
  return {
    project_id: 'project-1',
    source_name: null,
    variable_type: 'string',
    allowed_values: [],
    bindings: [],
    description: '',
    ...overrides,
  }
}

function PageRoute() {
  const { slug, id } = useParams<{ slug: string; id: string }>()
  return <VariableDetailPage slug={slug!} variableId={id!} />
}

function ListProbe() {
  const location = useLocation()
  return <p>list at {location.search}</p>
}

function renderPage(path: string, role: Persona = 'owner') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={personaAuth(role)}>
        <PersonaProject persona={role}>
          <MemoryRouter initialEntries={[path]}>
            <Routes>
              <Route path="/p/:slug/variables/:id" element={<PageRoute />} />
              <Route path="/p/:slug/variables" element={<ListProbe />} />
            </Routes>
          </MemoryRouter>
        </PersonaProject>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

/** Radix tabs switch on mousedown, not on click. */
const openTab = (tab: HTMLElement) => fireEvent.mouseDown(tab, { button: 0 })

const VARIANT = makeVariable({
  id: 'var-1',
  name: 'variant',
  description: 'Experiment arm',
  allowed_values: ['a', 'b'],
  bindings: ['page_data.variant'],
  open_drift_count: 1,
  context_count: 2,
})

beforeEach(() => {
  vi.mocked(variablesApi.list).mockResolvedValue([VARIANT])
  vi.mocked(variablesApi.values).mockResolvedValue([])
  vi.mocked(propertyEntriesApi.forProperty).mockResolvedValue([])
  vi.mocked(variableOverridesApi.list).mockResolvedValue([])
  vi.mocked(variableDriftsApi.list).mockResolvedValue({ items: [], total: 0 })
  vi.mocked(eventsApi.list).mockResolvedValue({ items: [] as never, total: 0 })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('variableDetailPath', () => {
  it('builds the page, tab and back-to-list addresses', () => {
    expect(variableDetailPath('demo', 'var-1')).toBe('/p/demo/variables/var-1')
    expect(variableDetailPath('demo', 'var-1', 'definition')).toBe('/p/demo/variables/var-1')
    expect(variableDetailPath('demo', 'var-1', 'drift')).toBe('/p/demo/variables/var-1?tab=drift')
    expect(variableListPath('demo', 'var-1')).toBe('/p/demo/variables?focus=var-1')
  })
})

describe('VariableDetailPage', () => {
  it('titles the page after the property and opens on its definition', async () => {
    renderPage('/p/demo/variables/var-1')

    expect(await screen.findByRole('heading', { level: 1, name: '${variant}' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Definition' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByLabelText('Name')).toHaveValue('variant')
    // Nothing to save until something changes.
    expect(screen.getByRole('button', { name: 'Save property' })).toBeDisabled()
    expect(screen.getByText('No changes')).toBeInTheDocument()
  })

  it('saves the definition and stays on the page', async () => {
    const saved = { ...VARIANT, description: 'Arm of the test' }
    vi.mocked(variablesApi.update).mockImplementation(async () => {
      vi.mocked(variablesApi.list).mockResolvedValue([saved])
      return saved
    })
    renderPage('/p/demo/variables/var-1')

    fireEvent.change(await screen.findByLabelText('Description'), { target: { value: 'Arm of the test' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save property' }))

    await waitFor(() =>
      expect(variablesApi.update).toHaveBeenCalledWith(
        'demo',
        'var-1',
        { description: 'Arm of the test' },
        null,
      ),
    )
    expect(await screen.findByText('Saved')).toBeInTheDocument()
    expect(screen.getByLabelText('Description')).toHaveValue('Arm of the test')
    expect(screen.getByRole('button', { name: 'Save property' })).toBeDisabled()
    expect(screen.getByRole('heading', { level: 1, name: '${variant}' })).toBeInTheDocument()
  })

  describe('after a drifted value is accepted', () => {
    const DRIFT: VariableValueDrift = {
      id: 'drift-1',
      variable_id: 'var-1',
      variable_name: 'variant',
      event_id: 'ev-1',
      event_name: 'checkout',
      scan_config_id: null,
      observed_values: ['c'],
      status: 'open',
      resolution_note: null,
      snoozed_until: null,
      resolved_at: null,
      resolved_by: null,
      detected_at: '2026-07-09T00:00:00Z',
    }

    async function acceptOnDriftTab() {
      openTab(screen.getByRole('tab', { name: /Drift/ }))
      fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
      await waitFor(() => expect(variablesApi.list).toHaveBeenCalledTimes(2))
      openTab(screen.getByRole('tab', { name: 'Definition' }))
      expect(await screen.findByRole('button', { name: 'Remove c' })).toBeInTheDocument()
    }

    beforeEach(() => {
      vi.mocked(variableDriftsApi.list).mockResolvedValue({ items: [DRIFT], total: 1 })
      vi.mocked(variableDriftsApi.action).mockImplementation(async () => {
        vi.mocked(variablesApi.list).mockResolvedValue([
          { ...VARIANT, allowed_values: ['a', 'b', 'c'], open_drift_count: 0 },
        ])
        return { ...DRIFT, status: 'accepted' }
      })
      vi.mocked(variablesApi.update).mockImplementation(async (_slug, _id, data) => ({
        ...VARIANT,
        allowed_values: ['a', 'b', 'c'],
        ...data,
      }))
    })

    it('shows the value on an untouched form, with nothing to save', async () => {
      renderPage('/p/demo/variables/var-1')
      await screen.findByLabelText('Name')
      await acceptOnDriftTab()

      expect(screen.getByText('No changes')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Save property' })).toBeDisabled()
    })

    it('keeps the value when a list edited before the accept is saved', async () => {
      renderPage('/p/demo/variables/var-1')
      fireEvent.click(await screen.findByRole('button', { name: 'Remove a' }))
      const input = screen.getByLabelText('Add possible value')
      fireEvent.change(input, { target: { value: 'd' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      await acceptOnDriftTab()

      fireEvent.click(screen.getByRole('button', { name: 'Save property' }))
      await waitFor(() =>
        expect(variablesApi.update).toHaveBeenCalledWith(
          'demo', 'var-1', { allowed_values: ['b', 'c', 'd'] }, null,
        ),
      )
    })

    it('keeps the value when Save is pressed while the accept is still running', async () => {
      const accept = vi.mocked(variableDriftsApi.action).getMockImplementation()!
      let finishAccept = () => {}
      const held = new Promise<void>((resolve) => { finishAccept = resolve })
      vi.mocked(variableDriftsApi.action).mockImplementation(async (...args) => {
        await held
        return accept(...args)
      })
      renderPage('/p/demo/variables/var-1')
      const input = await screen.findByLabelText('Add possible value')
      fireEvent.change(input, { target: { value: 'd' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      openTab(screen.getByRole('tab', { name: /Drift/ }))
      fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
      await waitFor(() => expect(variableDriftsApi.action).toHaveBeenCalled())
      openTab(screen.getByRole('tab', { name: 'Definition' }))
      fireEvent.click(screen.getByRole('button', { name: 'Save property' }))
      expect(await screen.findByText('Saving…')).toBeInTheDocument()
      expect(variablesApi.update).not.toHaveBeenCalled()

      finishAccept()
      await waitFor(() =>
        expect(variablesApi.update).toHaveBeenCalledWith(
          'demo', 'var-1', { allowed_values: ['a', 'b', 'c', 'd'] }, null,
        ),
      )
      expect(variablesApi.update).toHaveBeenCalledTimes(1)
    })
  })

  it('says when a type change could not be checked against the overrides, and Retry checks it', async () => {
    vi.mocked(variableOverridesApi.list).mockRejectedValue(new Error('timed out'))
    renderPage('/p/demo/variables/var-1')
    const type = await screen.findByLabelText('Type')
    await waitFor(() => expect(variableOverridesApi.list).toHaveBeenCalled())
    // Nothing to check until the type changes.
    expect(screen.queryByText(/Could not check whether per-event overrides/)).not.toBeInTheDocument()

    fireEvent.change(type, { target: { value: 'number' } })
    const alert = (await screen.findByText(/Could not check whether per-event overrides/)).closest('[role="alert"]')
    vi.mocked(variableOverridesApi.list).mockResolvedValue([
      { id: 'ov-1', variable_id: 'var-1', event_id: 'ev-1', event_name: 'checkout', values: ['abc'], required: false },
    ])
    fireEvent.click(within(alert as HTMLElement).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/Per-event overrides hold values not valid for .*abc/)).toBeInTheDocument()
    expect(screen.queryByText(/Could not check whether/)).not.toBeInTheDocument()
  })

  it('shows an override saved on its tab in the Events tab', async () => {
    const entry: PropertyEventEntry = {
      event_id: 'ev-1',
      event_name: 'checkout',
      event_type_id: 'et-1',
      status: 'active',
      required: false,
      values: ['a'],
      effective_values: ['a'],
      presence_rate: null,
      required_presence_threshold: null,
      suggested_required: null,
    }
    const override = {
      id: 'ov-1', variable_id: 'var-1', event_id: 'ev-1', event_name: 'checkout', values: ['a'], required: false,
    }
    vi.mocked(variableOverridesApi.list).mockResolvedValue([override])
    vi.mocked(propertyEntriesApi.forProperty).mockResolvedValue([entry])
    vi.mocked(variableOverridesApi.upsert).mockImplementation(async (_slug, _variable, _event, values) => {
      vi.mocked(propertyEntriesApi.forProperty).mockResolvedValue([{ ...entry, values, effective_values: values }])
      return { ...override, values }
    })
    vi.mocked(variableOverridesApi.clearValues).mockImplementation(async () => {
      vi.mocked(propertyEntriesApi.forProperty).mockResolvedValue([{ ...entry, values: null }])
      return { ...override, values: null }
    })
    renderPage('/p/demo/variables/var-1?tab=overrides')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit override for checkout' }))
    const input = screen.getByLabelText('Add override value')
    fireEvent.change(input, { target: { value: 'zz' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: 'Save override' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Save override' })).not.toBeInTheDocument())
    openTab(screen.getByRole('tab', { name: /Events/ }))
    expect(await within(await screen.findByRole('tabpanel')).findByText('zz')).toBeInTheDocument()

    // Deleting it falls back to the documented list there too.
    openTab(screen.getByRole('tab', { name: /Overrides/ }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete override for checkout' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(variableOverridesApi.clearValues).toHaveBeenCalled())
    openTab(screen.getByRole('tab', { name: /Events/ }))
    expect(await screen.findByText('Documented list')).toBeInTheDocument()
  })

  it('keeps edited override values across a tab switch, and asks before they are left behind', async () => {
    vi.mocked(variableOverridesApi.list).mockResolvedValue([
      { id: 'ov-1', variable_id: 'var-1', event_id: 'ev-1', event_name: 'checkout', values: ['a'], required: false },
    ])
    renderPage('/p/demo/variables/var-1?tab=overrides')
    fireEvent.click(await screen.findByRole('button', { name: 'Edit override for checkout' }))
    const leave = vi.fn()
    act(() => requestPageLeave(leave))
    expect(leave).toHaveBeenCalledTimes(1)

    const input = screen.getByLabelText('Add override value')
    fireEvent.change(input, { target: { value: 'zz' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    openTab(screen.getByRole('tab', { name: /Events/ }))
    // One panel on screen: the kept one is hidden.
    expect(await screen.findByRole('tabpanel', { name: /Events/ })).toBeInTheDocument()
    expect(screen.getAllByRole('tabpanel')).toHaveLength(1)

    act(() => requestPageLeave(leave))
    fireEvent.click(await screen.findByRole('button', { name: 'Keep editing' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(leave).toHaveBeenCalledTimes(1)

    openTab(screen.getByRole('tab', { name: /Overrides/ }))
    expect(screen.getByRole('button', { name: 'Remove zz' })).toBeVisible()
  })

  it('opens the tab named in the URL and says when there is no drift', async () => {
    renderPage('/p/demo/variables/var-1?tab=drift')

    expect(await screen.findByText('No value drift')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /Drift/ })).toHaveAttribute('aria-selected', 'true')
  })

  it('shows a viewer the definition as a read view, with nothing that writes', async () => {
    renderPage('/p/demo/variables/var-1', 'viewer')

    await screen.findByRole('heading', { level: 1, name: '${variant}' })
    expect(screen.getByRole('note')).toHaveTextContent(/viewer role/)
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.getByText('Name').tagName).toBe('DT')
    expect(screen.queryByRole('button', { name: 'Save property' })).not.toBeInTheDocument()
  })

  it('offers the way back to the list, with the row focused', async () => {
    renderPage('/p/demo/variables/var-1')

    fireEvent.click(await screen.findByRole('link', { name: 'Properties' }))
    expect(await screen.findByText('list at ?focus=var-1')).toBeInTheDocument()
  })

  it('says the property is gone, with the way back, when the list has no such id', async () => {
    renderPage('/p/demo/variables/var-missing')

    expect(await screen.findByText('Property not found')).toBeInTheDocument()
    const back = screen.getByRole('link', { name: 'Back to properties' })
    expect(back).toHaveAttribute('href', '/p/demo/variables')
  })

  it('lists overrides on their own tab, read-only for a viewer', async () => {
    vi.mocked(variableOverridesApi.list).mockResolvedValue([
      {
        id: 'ov-1',
        variable_id: 'var-1',
        event_id: 'ev-1',
        event_name: 'checkout',
        values: ['c'],
      } as never,
    ])
    renderPage('/p/demo/variables/var-1?tab=overrides', 'viewer')

    const panel = await screen.findByRole('tabpanel')
    expect(await within(panel).findByText('checkout')).toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: 'Save override' })).not.toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: /Delete override/ })).not.toBeInTheDocument()
  })
})
