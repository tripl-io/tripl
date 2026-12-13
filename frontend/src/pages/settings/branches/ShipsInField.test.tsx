import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PlanBranchSummary } from '@/types'
import { ShipsInField } from './ShipsInField'

const canWrite = vi.hoisted(() => ({ value: true }))
vi.mock('@/lib/permissions', () => ({ useCanWriteProject: () => canWrite.value }))
vi.mock('@/api/planBranches', () => ({ planBranchesApi: { setTargetVersion: vi.fn() } }))
const toastWarning = vi.hoisted(() => vi.fn())
vi.mock('sonner', () => ({ toast: { warning: toastWarning, success: vi.fn(), error: vi.fn() } }))

import { planBranchesApi } from '@/api/planBranches'

function branch(over: Partial<PlanBranchSummary> = {}): PlanBranchSummary {
  return { id: 'b-1', kind: 'working', status: 'draft', target_version: null, ...over } as PlanBranchSummary
}

function renderField(b: PlanBranchSummary) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <ShipsInField slug="demo" branch={b} />
    </QueryClientProvider>,
  )
}

describe('ShipsInField', () => {
  beforeEach(() => {
    canWrite.value = true
    vi.mocked(planBranchesApi.setTargetVersion).mockReset()
    toastWarning.mockReset()
  })

  it('saves the typed version and toasts the never-seen warning', async () => {
    vi.mocked(planBranchesApi.setTargetVersion).mockResolvedValue({
      branch_id: 'b-1',
      target_version: '6.21.0',
      seen: false,
      warning: 'Version 6.21.0 has not been seen yet.',
    })
    renderField(branch())
    fireEvent.click(screen.getByRole('button', { name: 'Set version' }))
    fireEvent.change(screen.getByLabelText('Ships in'), { target: { value: ' 6.21.0 ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(planBranchesApi.setTargetVersion).toHaveBeenCalledWith('demo', 'b-1', '6.21.0'),
    )
    await waitFor(() => expect(toastWarning).toHaveBeenCalledWith('Version 6.21.0 has not been seen yet.'))
  })

  it('clears the version when the input is emptied', async () => {
    vi.mocked(planBranchesApi.setTargetVersion).mockResolvedValue({
      branch_id: 'b-1',
      target_version: null,
      seen: true,
    })
    renderField(branch({ target_version: '1.0.0' }))
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
    fireEvent.change(screen.getByLabelText('Ships in'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(planBranchesApi.setTargetVersion).toHaveBeenCalledWith('demo', 'b-1', null),
    )
  })

  it('stays editable on a merged branch', () => {
    renderField(branch({ status: 'merged', target_version: '1.0.0' }))
    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument()
  })

  it('is read-only on a closed branch and for a viewer', () => {
    const { unmount } = renderField(branch({ status: 'closed', target_version: '1.0.0' }))
    expect(screen.getByText('1.0.0')).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
    unmount()
    canWrite.value = false
    renderField(branch({ target_version: '2.0.0' }))
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('renders nothing for a viewer when no version is set', () => {
    canWrite.value = false
    const { container } = renderField(branch())
    expect(container).toBeEmptyDOMElement()
  })
})
