import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { projectMembersApi } from '@/api/projectMembers'
import { trackerConfigApi } from '@/api/trackerConfig'
import { usersApi } from '@/api/users'
import { AuthContext } from '@/components/auth-context'
import { useConfirm } from '@/hooks/useConfirm'
import { myBranchReviewsKey, planBranchCountsKey } from '@/lib/queryKeys'
import { personaAuth } from '@/test/persona'
import { PersonaProject } from '@/test/PersonaProject'
import type { PlanBranchDiffSummary, PlanBranchSummary } from '@/types'
import type { DiffLoad } from './branchDiffModel'
import { BranchDetail } from './FeatureBranchDetail'

vi.mock('@/api/planBranches', () => ({
  planBranchesApi: {
    list: vi.fn(),
    get: vi.fn(),
    getConflicts: vi.fn(),
    listComments: vi.fn(),
    listImplementationTickets: vi.fn(),
    merge: vi.fn(),
    delete: vi.fn(),
  },
}))
vi.mock('@/api/trackerConfig', () => ({ trackerConfigApi: { get: vi.fn() } }))
vi.mock('@/api/branchSettings', () => ({ branchSettingsApi: { get: vi.fn() } }))
vi.mock('@/api/users', () => ({ usersApi: { list: vi.fn() } }))
vi.mock('@/api/projectMembers', () => ({ projectMembersApi: { list: vi.fn() } }))
vi.mock('@/api/metaFields', () => ({ metaFieldsApi: { list: vi.fn() } }))

const BRANCH: PlanBranchSummary = {
  id: 'feat-1',
  project_id: 'p-1',
  name: 'checkout-v2',
  kind: 'working',
  status: 'approved',
  description: '',
  base_revision_id: 'rev-1',
  created_by: null,
  merged_at: null,
  merged_by: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const NO_CHANGES: PlanBranchDiffSummary = {
  entries: [],
  summary: { added: 0, removed: 0, changed: 0 },
  behind_base: false,
}

const ONE_CHANGE: PlanBranchDiffSummary = {
  entries: [{ entity_type: 'event', kind: 'added', name: 'checkout', parent: null }],
  summary: { added: 1, removed: 0, changed: 0 },
  behind_base: false,
}

function Detail({ diff, diffLoad }: { diff: PlanBranchDiffSummary | undefined; diffLoad: DiffLoad }) {
  const { confirm, dialog } = useConfirm()
  return (
    <>
      {dialog}
      <BranchDetail
        slug="demo"
        branch={BRANCH}
        notFound={false}
        diff={diff}
        diffLoad={diffLoad}
        confirm={confirm}
        branches={[BRANCH]}
      />
    </>
  )
}

function renderDetail(diff: PlanBranchDiffSummary | undefined, status: DiffLoad['status']) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={personaAuth('owner')}>
        <PersonaProject persona="owner">
          <MemoryRouter initialEntries={['/p/demo/branches/feat-1']}>
            <Detail
              diff={diff}
              diffLoad={{ status, error: status === 'error' ? new Error('timed out') : null, retry: vi.fn() }}
            />
          </MemoryRouter>
        </PersonaProject>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return client
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(planBranchesApi.get).mockResolvedValue({ ...BRANCH, reviewers: [], approvals: [] })
  vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
  vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
  vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([])
  vi.mocked(planBranchesApi.merge).mockResolvedValue({ ...BRANCH, status: 'merged' } as never)
  vi.mocked(planBranchesApi.delete).mockResolvedValue(undefined as never)
  vi.mocked(usersApi.list).mockResolvedValue([])
  vi.mocked(projectMembersApi.list).mockResolvedValue([])
  vi.mocked(metaFieldsApi.list).mockResolvedValue([])
  vi.mocked(branchSettingsApi.get).mockResolvedValue({
    id: 's-1',
    project_id: 'p-1',
    min_approvals: 0,
    block_self_approval: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  })
  vi.mocked(trackerConfigApi.get).mockResolvedValue({
    id: null,
    project_id: 'p-1',
    enabled: false,
    tracker_type: 'jira',
    base_url: '',
    project_key: '',
    auth_email: '',
    issue_type: 'Task',
    api_token_set: false,
    created_at: null,
    updated_at: null,
  })
})

describe('merging a branch', () => {
  it.each<[string, PlanBranchDiffSummary | undefined]>([
    ['the diff never loaded', undefined],
    ['only an older diff is left after a failed refresh', ONE_CHANGE],
  ])('says the changes are unknown when %s, and still merges', async (_case, diff) => {
    renderDetail(diff, 'error')
    fireEvent.click(await screen.findByRole('button', { name: 'Merge to main' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('The list of changes could not be loaded')
    expect(dialog).toHaveTextContent('If the branch removes properties')
    expect(dialog).not.toHaveTextContent(/\d+ changes?/)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Merge anyway' }))
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
  })

  it('counts what lands when the diff is loaded', async () => {
    renderDetail(ONE_CHANGE, 'success')
    fireEvent.click(await screen.findByRole('button', { name: 'Merge to main' }))
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Merge 1 change into main')
  })

  it('counts nothing as nothing when the diff loaded empty', async () => {
    renderDetail(NO_CHANGES, 'success')
    fireEvent.click(await screen.findByRole('button', { name: 'Merge to main' }))
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Merge 0 changes into main?')
  })
})

describe('deleting a branch', () => {
  it('refreshes the review queue on Home and the counted branch list', async () => {
    const client = renderDetail(NO_CHANGES, 'success')
    client.setQueryData(myBranchReviewsKey(), [])
    client.setQueryData(planBranchCountsKey('demo'), { items: [BRANCH], total: 1 })

    fireEvent.click(await screen.findByRole('button', { name: 'Delete branch' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(client.getQueryState(myBranchReviewsKey())?.isInvalidated).toBe(true))
    expect(client.getQueryState(planBranchCountsKey('demo'))?.isInvalidated).toBe(true)
  })
})
