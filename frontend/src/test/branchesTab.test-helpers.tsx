import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { expect, vi } from 'vitest'
import { planBranchesApi } from '@/api/planBranches'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { BranchesTab } from '@/pages/settings/BranchesTab'
import { personaAuth, type Persona } from '@/test/persona'
import { PersonaProject } from '@/test/PersonaProject'
import type {
  ImplementationTicket,
  PlanBranchSummary,
  ProjectBranchSettings,
  ProjectTrackerConfig,
  Role,
  UserListItem,
} from '@/types'

export function makeUser(overrides: Partial<UserListItem>): UserListItem {
  return {
    id: 'u-1',
    email: 'user@example.com',
    name: null,
    role: 'member',
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

// created_by arrives from the API as a bare user id; the tab resolves it
// against this roster (name, falling back to email).
export const USERS = [
  makeUser({ id: 'u-maya', name: 'Maya R.', email: 'maya@example.com' }),
  makeUser({ id: 'u-priya', name: 'Priya S.', email: 'priya@example.com' }),
]

export function makeSettings(overrides: Partial<ProjectBranchSettings>): ProjectBranchSettings {
  return {
    id: 's-1',
    project_id: 'p-1',
    min_approvals: 1,
    block_self_approval: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

export function makeBranch(overrides: Partial<PlanBranchSummary>): PlanBranchSummary {
  return {
    id: 'b-1',
    project_id: 'p-1',
    name: 'main',
    kind: 'main',
    status: 'merged',
    description: '',
    base_revision_id: null,
    created_by: null,
    merged_at: null,
    merged_by: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

export const MAIN = makeBranch({ id: 'main-1', name: 'main', kind: 'main', status: 'merged' })
export const FEATURE = makeBranch({
  id: 'feat-1',
  name: 'checkout-v2',
  kind: 'working',
  status: 'approved',
  created_by: 'u-maya',
})
export const MERGED = makeBranch({
  id: 'feat-merged',
  name: 'checkout-v3',
  kind: 'working',
  status: 'merged',
  created_by: 'u-maya',
  merged_at: '2026-02-01T00:00:00Z',
  merged_by: 'u-maya',
})

export function makeTrackerConfig(
  overrides: Partial<ProjectTrackerConfig> = {},
): ProjectTrackerConfig {
  return {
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
    ...overrides,
  }
}

/** Merge to main stays disabled until the selected branch's diff has loaded
 * (the confirm reads it), and the diff is no longer prefetched by a per-row
 * fan-out — so wait for the button to come live before clicking. */
export async function clickMerge() {
  const button = await screen.findByRole('button', { name: /Merge to main/i })
  await waitFor(() => expect(button).toBeEnabled())
  fireEvent.click(button)
}

/** Every merge now asks first: the plain case's confirm is "Merge". */
export async function confirmMerge() {
  fireEvent.click(await screen.findByRole('button', { name: 'Merge' }))
}

export function makeTicket(overrides: Partial<ImplementationTicket> = {}): ImplementationTicket {
  return {
    id: 't-1',
    project_id: 'p-1',
    branch_id: 'feat-merged',
    tracker_type: 'jira',
    external_id: '10042',
    external_key: 'ENG-42',
    external_url: 'https://example.atlassian.net/browse/ENG-42',
    status: 'open',
    summary: 'Implement checkout-v3',
    event_ids: ['e-1'],
    created_at: '2026-02-01T00:00:00Z',
    updated_at: '2026-02-01T00:00:00Z',
    closed_at: null,
    ...overrides,
  }
}

/** The four queries a feature-branch detail always fires; ticket-focused tests
 * only care about the fifth. */
export function mockBranchDetailQueries(items: PlanBranchSummary[]) {
  vi.mocked(planBranchesApi.list).mockResolvedValue({ items, total: items.length })
  vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
  vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
  vi.mocked(planBranchesApi.diff).mockResolvedValue({
    behind_base: false,
    summary: { added: 0, removed: 0, changed: 0 },
    entries: [],
  })
}

/** The selected branch comes from the route, so the tab is mounted behind the
 * real `/p/:slug/branches/:branchId` routes — selecting a branch in the
 * list navigates, exactly as it does in the app. */
export function BranchesTabRoute() {
  const { branchId } = useParams<{ branchId?: string }>()
  return <BranchesTab slug="demo" branchId={branchId} />
}

export function authAs(role: Role): AuthContextValue {
  return {
    user: {
      id: `${role}-1`,
      email: `${role}@example.com`,
      name: role,
      role,
      is_platform_admin: false,
      orgs: [],
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    },
    status: 'authenticated',
    error: null,
    isLoggingOut: false,
    logout: async () => {},
    refresh: () => {},
  }
}

/** Rendered as an owner unless a test says otherwise: the merge policy form is
 * owner-only, and most tests here exercise the full set of actions. */
export function renderTab(branchId?: string, role: Persona = 'owner', search = '') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const path = `/p/demo/branches${branchId ? `/${branchId}` : ''}${search}`
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={personaAuth(role)}>
        <PersonaProject persona={role}>
          <MemoryRouter initialEntries={[path]}>
            <Routes>
              <Route path="/p/:slug/branches" element={<BranchesTabRoute />} />
              <Route path="/p/:slug/branches/:branchId" element={<BranchesTabRoute />} />
            </Routes>
          </MemoryRouter>
        </PersonaProject>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}
