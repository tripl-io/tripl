import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { variablesApi } from '@/api/variables'
import type { Variable, VariableValueContext } from '@/types'
import { VariableObservedSection } from './VariableObservedSection'

vi.mock('@/api/variables', () => ({
  variablesApi: { values: vi.fn(), clearValues: vi.fn() },
}))

const VARIABLE: Variable = {
  id: 'var-1',
  project_id: 'project-1',
  name: 'variant',
  source_name: null,
  variable_type: 'string',
  allowed_values: [],
  bindings: [],
  description: '',
  context_count: 1,
}

const CONTEXT: VariableValueContext = {
  id: 'ctx-1',
  variable_id: 'var-1',
  variable_name: 'variant',
  event_id: 'ev-1',
  event_name: 'checkout',
  field_definition_id: 'fd-1',
  field_name: 'variant',
  field_display_name: 'Variant',
  source_column: 'variant',
  value_kind: 'low',
  observed_count: 1,
  values: ['a'],
}

const EMPTY = 'No values observed yet.'

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <VariableObservedSection slug="demo" branchId={null} variable={VARIABLE} canWrite />
    </QueryClientProvider>,
  )
  return client
}

beforeEach(() => {
  vi.resetAllMocks()
})

describe('VariableObservedSection', () => {
  it('says it is loading, not that there are no values', () => {
    vi.mocked(variablesApi.values).mockReturnValue(new Promise(() => {}))
    renderSection()
    expect(screen.getByText('Loading observed values…')).toBeInTheDocument()
    expect(screen.queryByText(EMPTY)).not.toBeInTheDocument()
  })

  it('says the load failed, and Retry brings the values in', async () => {
    vi.mocked(variablesApi.values).mockRejectedValueOnce(new Error('timed out'))
    vi.mocked(variablesApi.values).mockResolvedValue([CONTEXT])
    renderSection()

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent("Couldn't load the observed values")
    expect(screen.queryByText(EMPTY)).not.toBeInTheDocument()
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('checkout')).toBeInTheDocument()
  })

  it('says there are none once the answer is empty', async () => {
    vi.mocked(variablesApi.values).mockResolvedValue([])
    renderSection()
    expect(await screen.findByText(EMPTY)).toBeInTheDocument()
  })

  it('keeps the values on screen when a refresh fails, and says so', async () => {
    vi.mocked(variablesApi.values).mockResolvedValueOnce([CONTEXT])
    vi.mocked(variablesApi.values).mockRejectedValue(new Error('timed out'))
    const client = renderSection()
    await screen.findByText('checkout')
    await client.invalidateQueries()
    await waitFor(() => expect(screen.getByText(/Could not refresh the observed values/)).toBeInTheDocument())
    expect(screen.getByText('checkout')).toBeInTheDocument()
  })

  it('says the values come from the whole column', async () => {
    vi.mocked(variablesApi.values).mockResolvedValue([CONTEXT])
    renderSection()
    expect(await screen.findByRole('columnheader', { name: 'Column values' })).toBeInTheDocument()
    expect(
      screen.getByText('Values are sampled from the whole column, so an event may list values it never sent.'),
    ).toBeInTheDocument()
  })
})
