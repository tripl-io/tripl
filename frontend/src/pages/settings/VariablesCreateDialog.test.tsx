import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { variablesApi } from '@/api/variables'
import { projectKey, projectsKey } from '@/lib/queryKeys'

import { VariablesCreateDialog } from './VariablesCreateDialog'

vi.mock('@/api/variables', () => ({ variablesApi: { create: vi.fn() } }))

afterEach(() => vi.clearAllMocks())

describe('VariablesCreateDialog', () => {
  it('refreshes both project reads the counts come from', async () => {
    vi.mocked(variablesApi.create).mockResolvedValue({} as never)
    const queryClient = new QueryClient()
    queryClient.setQueryData(projectKey('demo'), {})
    queryClient.setQueryData(projectsKey(), [])
    const onClose = vi.fn()
    render(
      <QueryClientProvider client={queryClient}>
        <VariablesCreateDialog
          slug="demo"
          branchId={null}
          example={{ binding: 'properties.spot_id', token: '{spot_id}' } as never}
          onClose={onClose}
        />
      </QueryClientProvider>,
    )

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'spot_id' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(queryClient.getQueryState(projectsKey())?.isInvalidated).toBe(true)
    expect(queryClient.getQueryState(projectKey('demo'))?.isInvalidated).toBe(true)
  })
})
