import type { FormEvent, ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { variablesApi } from '@/api/variables'
import type { Variable } from '@/types'
import { useVariableDefinitionDraft, type VariableDefinitionDraft } from './useVariableDefinitionDraft'

vi.mock('@/api/variables', () => ({ variablesApi: { list: vi.fn(), update: vi.fn() } }))

const VARIABLE: Variable = {
  id: 'var-1',
  project_id: 'project-1',
  name: 'variant',
  source_name: null,
  variable_type: 'number',
  allowed_values: ['1', '2'],
  bindings: ['page.variant'],
  description: 'Arm',
  json_schema: null,
}

function renderDraft() {
  const client = new QueryClient()
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const onSaved = vi.fn()
  const view = renderHook(
    ({ variable }) =>
      useVariableDefinitionDraft({ slug: 'demo', branchId: null, variable, canWrite: true, onSaved }),
    { wrapper, initialProps: { variable: VARIABLE } },
  )
  return { ...view, onSaved }
}

const submit = (draft: VariableDefinitionDraft) =>
  act(() => {
    draft.handleSubmit({ preventDefault: () => {}, currentTarget: null } as unknown as FormEvent<HTMLFormElement>)
  })

const sentBody = () => vi.mocked(variablesApi.update).mock.calls[0]?.[2]

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(variablesApi.list).mockResolvedValue([VARIABLE])
  vi.mocked(variablesApi.update).mockImplementation(async (_slug, _id, data) => ({ ...VARIABLE, ...data }))
})

describe('useVariableDefinitionDraft', () => {
  it.each<[string, (draft: VariableDefinitionDraft) => void, object]>([
    ['name', (d) => d.setName('arm'), { name: 'arm' }],
    ['description', (d) => d.setDescription(''), { description: '' }],
    ['documented values', (d) => d.setAllowedValues([]), { allowed_values: [] }],
    ['bindings', (d) => d.setBindings(['page.arm']), { bindings: ['page.arm'] }],
    // The backend judges the type and its schema as a pair, so both go.
    ['schema', (d) => d.setSchema({ type: 'integer' }), { variable_type: 'number', json_schema: { type: 'integer' } }],
    ['type', (d) => d.setType('string'), { variable_type: 'string', json_schema: null }],
  ])('sends only the edited %s, and is clean once saved', async (_field, edit, body) => {
    const { result, onSaved } = renderDraft()
    act(() => edit(result.current))
    expect(result.current.dirty).toBe(true)
    submit(result.current)
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    expect(sentBody()).toEqual(body)
    // Before any refetch: the prop is still the old row.
    expect(result.current.dirty).toBe(false)
  })

  it.each<[string, (draft: VariableDefinitionDraft) => void, Partial<Variable>, object]>([
    [
      'documented values',
      (d) => d.setAllowedValues(['2', '4']),
      { allowed_values: ['1', '2', '3'] },
      { allowed_values: ['2', '3', '4'] },
    ],
    [
      'bindings',
      (d) => d.setBindings(['page.arm']),
      { bindings: ['page.variant', 'page.found'] },
      { bindings: ['page.found', 'page.arm'] },
    ],
  ])('keeps %s the server gained that this form never saw', async (_field, edit, stored, body) => {
    vi.mocked(variablesApi.list).mockResolvedValue([{ ...VARIABLE, ...stored }])
    const { result, onSaved } = renderDraft()
    act(() => edit(result.current))
    submit(result.current)
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    expect(sentBody()).toEqual(body)
    expect(result.current).toMatchObject({ dirty: false })
  })

  it('does not overwrite a list it could not read, and keeps the edit', async () => {
    vi.mocked(variablesApi.list).mockRejectedValue(new Error('timed out'))
    const { result, onSaved } = renderDraft()
    act(() => result.current.setAllowedValues(['1', '2', '4']))
    submit(result.current)
    await waitFor(() => expect(result.current.updateMut.error).toEqual(new Error('timed out')))
    expect(variablesApi.update).not.toHaveBeenCalled()
    expect(onSaved).not.toHaveBeenCalled()
    expect(result.current).toMatchObject({ allowedValues: ['1', '2', '4'], dirty: true })
  })

  it('closes without a request when nothing was edited', () => {
    const { result, onSaved } = renderDraft()
    submit(result.current)
    expect(onSaved).toHaveBeenCalledTimes(1)
    expect(variablesApi.update).not.toHaveBeenCalled()
  })

  it('takes in every field changed on the server while untouched', () => {
    const { result, rerender } = renderDraft()
    rerender({
      variable: {
        ...VARIABLE,
        name: 'arm',
        variable_type: 'string',
        json_schema: { type: 'string', format: 'uuid' },
        description: 'New',
        allowed_values: ['1', '2', '3'],
        bindings: [],
      },
    })
    expect(result.current).toMatchObject({
      name: 'arm',
      type: 'string',
      schema: { type: 'string', format: 'uuid' },
      description: 'New',
      allowedValues: ['1', '2', '3'],
      bindings: [],
      dirty: false,
    })
  })

  it('does not count a bound set and cleared again as an edit of the schema', () => {
    const { result, rerender } = renderDraft()
    act(() => result.current.setSchema({ type: 'number', minimum: undefined, enum: [] } as never))
    expect(result.current.dirty).toBe(false)
    rerender({ variable: { ...VARIABLE, json_schema: { type: 'integer' } } })
    expect(result.current.schema).toEqual({ type: 'integer' })
  })

  it('keeps text typed while the save is running as an unsaved edit', async () => {
    let answer: (saved: Variable) => void = () => {}
    vi.mocked(variablesApi.update).mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const { result, onSaved } = renderDraft()
    act(() => result.current.setName('arm'))
    submit(result.current)
    act(() => result.current.setDescription('Typed later'))
    await act(async () => answer({ ...VARIABLE, name: 'arm' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(result.current).toMatchObject({ name: 'arm', description: 'Typed later', dirty: true })
  })
})
