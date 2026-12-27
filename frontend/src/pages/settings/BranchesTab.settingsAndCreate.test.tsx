import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { ApiError } from '@/api/client'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { projectMembersApi } from '@/api/projectMembers'
import { trackerConfigApi } from '@/api/trackerConfig'
import { usersApi } from '@/api/users'
import { AuthContext } from '@/components/auth-context'
import { BranchProvider } from '@/components/branch-context'
import { useActiveBranchId } from '@/hooks/useBranch'
import {
  authAs,
  BranchesTabRoute,
  FEATURE,
  MAIN,
  makeBranch,
  makeSettings,
  makeTrackerConfig,
  MERGED,
  mockBranchDetailQueries,
  renderTab,
  USERS,
} from '@/test/branchesTab.test-helpers'

vi.mock('@/api/planBranches', () => ({
  planBranchesApi: {
    list: vi.fn(),
    get: vi.fn(),
    diff: vi.fn(),
    getConflicts: vi.fn(),
    getUpdatePreview: vi.fn(),
    updateFromMain: vi.fn(),
    listComments: vi.fn(),
    create: vi.fn(),
    delete: vi.fn(),
    transition: vi.fn(),
    merge: vi.fn(),
    createComment: vi.fn(),
    saveResolution: vi.fn(),
    revert: vi.fn(),
    listImplementationTickets: vi.fn(),
    addReviewer: vi.fn(),
    removeReviewer: vi.fn(),
  },
}))

vi.mock('@/api/trackerConfig', () => ({
  trackerConfigApi: {
    get: vi.fn(),
    update: vi.fn(),
  },
}))

vi.mock('@/api/branchSettings', () => ({
  branchSettingsApi: {
    get: vi.fn(),
    update: vi.fn(),
  },
}))

vi.mock('@/api/users', () => ({
  usersApi: {
    list: vi.fn(),
    updateRole: vi.fn(),
  },
}))

vi.mock('@/api/projectMembers', () => ({
  projectMembersApi: {
    list: vi.fn(),
    add: vi.fn(),
    updateRole: vi.fn(),
    remove: vi.fn(),
  },
}))

vi.mock('@/api/metaFields', () => ({
  metaFieldsApi: {
    list: vi.fn(),
  },
}))

beforeEach(() => {
  vi.mocked(usersApi.list).mockResolvedValue(USERS)
  // The reviewer picker offers the project's members, not the whole roster;
  // here everyone on the roster is a member.
  vi.mocked(projectMembersApi.list).mockResolvedValue(
    USERS.map((u) => ({
      user_id: u.id,
      name: u.name,
      email: u.email,
      role: 'editor' as const,
      added_at: '2026-01-01T00:00:00Z',
    })),
  )
  vi.mocked(metaFieldsApi.list).mockResolvedValue([])
  // Every query the tab can issue answers with a valid, empty payload unless a
  // test says otherwise. A bare vi.fn() resolves to undefined, which react-query
  // turns into an error — so the panels a test does not look at used to run in
  // their error state, and a regression there could not show.
  vi.mocked(branchSettingsApi.get).mockResolvedValue(makeSettings({}))
  vi.mocked(planBranchesApi.get).mockImplementation(async (_slug, branchId) => ({
    ...([MAIN, FEATURE, MERGED].find((branch) => branch.id === branchId) ??
      makeBranch({ id: branchId, name: branchId, kind: 'working', status: 'draft' })),
    reviewers: [],
    approvals: [],
  }))
  vi.mocked(planBranchesApi.diff).mockResolvedValue({
    entries: [],
    summary: { added: 0, removed: 0, changed: 0 },
    behind_base: false,
  })
  vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
  vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
  vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([])
  vi.mocked(trackerConfigApi.get).mockResolvedValue(makeTrackerConfig())
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('BranchesTab review flows', () => {
  it('shows a failed policy load with a retry, not "Loading policy…" forever', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })
    vi.mocked(branchSettingsApi.get)
      .mockRejectedValueOnce(new Error('Network down'))
      .mockResolvedValue(makeSettings({}))

    renderTab()

    fireEvent.click(await screen.findByRole('button', { name: /Merge policy/i }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('Could not load the merge policy')).toBeInTheDocument()
    expect(within(dialog).getByText('Network down')).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: /Retry/ }))
    expect(await within(dialog).findByLabelText('Required approvals')).toBeInTheDocument()
  })

  it('refuses a required-approvals value outside 0-100', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })

    renderTab()

    fireEvent.click(await screen.findByRole('button', { name: /Merge policy/i }))
    const dialog = await screen.findByRole('dialog')
    const input = await within(dialog).findByLabelText('Required approvals')
    await waitFor(() => expect(input).toHaveValue(1))

    fireEvent.change(input, { target: { value: '150' } })

    expect(within(dialog).getByText('Enter a whole number from 0 to 100.')).toBeInTheDocument()
    expect(input).toHaveAttribute('aria-invalid', 'true')
    const save = within(dialog).getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    fireEvent.submit(save.closest('form')!)
    expect(branchSettingsApi.update).not.toHaveBeenCalled()
  })

  it("refreshes the branch's own editor caches after a revert", async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 1 },
      entries: [
        {
          entity_type: 'event',
          kind: 'changed',
          name: 'purchase',
          parent: 'track',
          entity_id: 'ev-1',
          changes: ['title changed'],
          field_changes: [{ field: 'title', before: 'x', after: 'y', items: [] }],
        },
      ],
    })
    vi.mocked(planBranchesApi.revert).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    const invalidate = vi.spyOn(QueryClient.prototype, 'invalidateQueries')

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /purchase/, expanded: false }))
    fireEvent.click(screen.getByRole('button', { name: 'Revert title' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Revert' }))

    // The event editor fills from ['event', slug, branchId, eventId]; a stale
    // copy there would save the reverted values straight back.
    await waitFor(() => {
      const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
      for (const key of [
        ['event', 'demo', 'feat-1'],
        ['eventTags', 'demo', 'feat-1'],
        ['eventHistory', 'demo', 'feat-1'],
        ['events', 'demo', 'feat-1'],
        ['planBranchCounts', 'demo'],
      ]) {
        expect(keys).toContainEqual(key)
      }
    })
  })

  it('does not rebuild the counted list for a status change', async () => {
    const ready = makeBranch({
      id: 'feat-r',
      name: 'ready-one',
      kind: 'working',
      status: 'ready_for_review',
      created_by: 'u-maya',
    })
    mockBranchDetailQueries([MAIN, ready])
    vi.mocked(planBranchesApi.transition).mockResolvedValue({} as never)
    const countedCalls = () =>
      vi
        .mocked(planBranchesApi.list)
        .mock.calls.filter(([, options]) => options?.include_diff_counts === true).length

    renderTab('feat-r')

    await waitFor(() => expect(countedCalls()).toBe(1))
    const approve = await screen.findByRole('button', { name: 'Approve' })
    await waitFor(() => expect(approve).toBeEnabled())
    fireEvent.click(approve)
    await waitFor(() =>
      expect(planBranchesApi.transition).toHaveBeenCalledWith('demo', 'feat-r', 'approve'),
    )
    // The plain list refetches for the new status; the per-branch snapshot
    // sweep behind the badges does not, because an approval moves no count.
    await waitFor(() =>
      expect(
        vi.mocked(planBranchesApi.list).mock.calls.filter(([, options]) => !options).length,
      ).toBeGreaterThan(1),
    )
    expect(countedCalls()).toBe(1)
  })

  it('stops making Approve the primary once your own approval stands', async () => {
    const ready = makeBranch({
      id: 'feat-r',
      name: 'ready-one',
      kind: 'working',
      status: 'ready_for_review',
      created_by: 'u-maya',
    })
    mockBranchDetailQueries([MAIN, ready])
    vi.mocked(branchSettingsApi.get).mockResolvedValue(makeSettings({ min_approvals: 2 }))
    vi.mocked(planBranchesApi.get).mockResolvedValue({
      ...ready,
      reviewers: [],
      approvals: [{ user_id: 'owner-1', approved_at: '2026-01-02T00:00:00Z', stale: false, lost_access: false }],
    })

    renderTab('feat-r')

    await screen.findByText('Approvals 1/2')
    const approve = await screen.findByRole('button', { name: 'Approve' })
    // Filled means "your next step"; with your approval in, it is not.
    expect(approve).toHaveClass('border-input')
    expect(approve).not.toHaveClass('bg-accent-solid')
  })

  it('switches the shell back to main when the active branch is deleted', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.delete).mockResolvedValue(undefined as never)
    localStorage.setItem('tripl-branch:demo', FEATURE.id)

    function ActiveBranch() {
      return <output aria-label="active branch">{useActiveBranchId() ?? 'main'}</output>
    }
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={authAs('owner')}>
          <MemoryRouter initialEntries={[`/p/demo/branches/${FEATURE.id}`]}>
            <BranchProvider slug="demo">
              <ActiveBranch />
              <Routes>
                <Route path="/p/:slug/branches" element={<BranchesTabRoute />} />
                <Route path="/p/:slug/branches/:branchId" element={<BranchesTabRoute />} />
              </Routes>
            </BranchProvider>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    const active = screen.getByRole('status', { name: 'active branch' })
    expect(active).toHaveTextContent(FEATURE.id)

    fireEvent.click(await screen.findByRole('button', { name: 'Delete branch' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(active).toHaveTextContent('main'))
    expect(localStorage.getItem('tripl-branch:demo')).toBeNull()
  })

  it('reaches the settings dialogs through the narrow-screen menu', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })

    renderTab()

    fireEvent.keyDown(await screen.findByRole('button', { name: 'Branch settings' }), {
      key: 'Enter',
    })
    fireEvent.click(await screen.findByRole('menuitem', { name: /Merge policy/ }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Merge policy')).toBeInTheDocument()
  })

  it('marks the words a long text change touched, on each side', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 1 },
      entries: [
        {
          entity_type: 'event',
          kind: 'changed',
          name: 'purchase',
          parent: 'track',
          changes: ['description changed'],
          field_changes: [
            {
              field: 'description',
              before: 'Fired when the user completes a purchase on the web checkout',
              after: 'Fired when the user completes a purchase on the mobile checkout',
              items: [],
            },
          ],
        },
      ],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /purchase/, expanded: false }))
    expect(screen.getByText('web').closest('del')).not.toBeNull()
    expect(screen.getByText('mobile').closest('ins')).not.toBeNull()
    // The shared words are not marked on either side.
    for (const shared of screen.getAllByText(/Fired when the user completes/)) {
      expect(shared.closest('del, ins')).toBeNull()
    }
  })
})


describe('BranchesTab — creating a branch and starting work on it', () => {
  function ActiveBranch() {
    return <output aria-label="active branch">{useActiveBranchId() ?? 'main'}</output>
  }

  function renderAt(path: string) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={authAs('owner')}>
          <MemoryRouter initialEntries={[path]}>
            <BranchProvider slug="demo">
              <ActiveBranch />
              <Routes>
                <Route path="/p/:slug/branches" element={<BranchesTabRoute />} />
                <Route path="/p/:slug/branches/:branchId" element={<BranchesTabRoute />} />
              </Routes>
            </BranchProvider>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
  }

  it("opens the New branch dialog from the switcher's ?new=1", async () => {
    mockBranchDetailQueries([MAIN, FEATURE])
    renderAt('/p/demo/branches?new=1')

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('New branch')).toBeInTheDocument()
  })

  it('refuses a name with spaces, offers a usable one, and a taken one', async () => {
    mockBranchDetailQueries([MAIN, FEATURE])
    renderAt('/p/demo/branches?new=1')

    const dialog = await screen.findByRole('dialog')
    const name = within(dialog).getByLabelText('Name')
    fireEvent.change(name, { target: { value: 'Bad name with spaces!!' } })
    expect(within(dialog).getByText('Branch names cannot contain spaces.')).toBeInTheDocument()
    expect(name).toHaveAttribute('aria-invalid', 'true')

    fireEvent.click(within(dialog).getByRole('button', { name: 'Use bad-name-with-spaces' }))
    expect(name).toHaveValue('bad-name-with-spaces')
    expect(name).not.toHaveAttribute('aria-invalid')

    fireEvent.change(name, { target: { value: 'checkout-v2' } })
    expect(within(dialog).getByText('A branch with this name already exists.')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create branch' }))
    expect(planBranchesApi.create).not.toHaveBeenCalled()
  })

  it('switches to the new branch by default and says so', async () => {
    mockBranchDetailQueries([MAIN])
    const created = makeBranch({ id: 'feat-new', name: 'paywall-copy', kind: 'working', status: 'draft' })
    vi.mocked(planBranchesApi.create).mockResolvedValue(created)
    const success = vi.spyOn(toast, 'success')
    renderAt('/p/demo/branches')

    // The empty project's pane teaches the flow and offers the first branch.
    expect(await screen.findByText('Propose plan changes safely')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Create a branch' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByLabelText('Switch to this branch now')).toBeChecked()
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'paywall-copy' } })
    // The refetch after the create lists it, as the server would.
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, created], total: 2 })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create branch' }))

    await waitFor(() => expect(screen.getByRole('status', { name: 'active branch' })).toHaveTextContent('feat-new'))
    expect(success).toHaveBeenCalledWith(expect.stringContaining('Switched to paywall-copy'))
  })
})

describe('BranchesTab "Update from main" header', () => {
  function behindDiff() {
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: true,
      summary: { added: 0, removed: 0, changed: 1 },
      entries: [
        {
          entity_type: 'variable',
          kind: 'changed',
          name: 'plan',
          parent: null,
          changes: [],
          field_changes: [],
          before: null,
          after: null,
        },
      ],
    })
  }

  it('says safe to merge only on a confirmed answer, and offers the update', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({
      entities: [],
      unresolved_count: 0,
      behind: true,
      overlap_count: 0,
      merge_blocked: false,
      updatable: true,
    })
    behindDiff()

    renderTab('feat-1')

    expect(
      await screen.findByText('Main has newer changes to other entities — safe to merge.'),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Update from main' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Merge to main/ })).toBeInTheDocument()
  })

  it.each([
    'event_type',
    'field_definition',
    'event',
    'variable',
    'meta_field',
    'relation',
  ] as const)('leaves the merge open to a %s conflict a choice settles', async (entity_type) => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({
      entities: [
        {
          entity_type,
          name: 'checkout',
          parent: null,
          label: 'checkout',
          added_on_both: false,
          fields: [
            {
              field: 'description',
              base: 'a',
              ours: 'b',
              theirs: 'c',
              choice: 'theirs',
              dependents: 0,
              main_value_hash: 'h-checkout-desc',
            },
          ],
        },
      ],
      unresolved_count: 0,
      behind: true,
      overlap_count: 1,
      merge_blocked: false,
      updatable: true,
    })
    behindDiff()

    renderTab('feat-1')

    expect(await screen.findByText(/also changed on main — resolve below/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Merge to main/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Update from main first/ })).not.toBeInTheDocument()
  })

  it('leads the merge through the update when the merge would refuse', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({
      entities: [],
      unresolved_count: 0,
      behind: true,
      overlap_count: 0,
      merge_blocked: true,
      updatable: true,
    })
    behindDiff()

    renderTab('feat-1')

    expect(
      await screen.findByText(/Some of main’s changes clash with this branch/),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Update from main first/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Merge to main/ })).not.toBeInTheDocument()
  })

  it('never offers the update on a base that cannot take it', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({
      entities: [],
      unresolved_count: 0,
      behind: true,
      overlap_count: 0,
      merge_blocked: true,
      updatable: false,
    })
    behindDiff()

    renderTab('feat-1')

    expect(await screen.findByText(/Copy your changes to a new branch/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Update from main/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Merge to main/ })).toBeInTheDocument()
  })
})

describe('BranchesTab ?policy=1', () => {
  it('opens the Merge policy dialog on arrival and drops the param on close', async () => {
    renderTab(undefined, 'owner', '?policy=1')
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Merge policy')).toBeInTheDocument()
    expect(await within(dialog).findByText('Also checked on every merge')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })
})

describe('BranchesTab — a failed load or create', () => {
  it('says the list did not load, instead of reporting no branches, and retries', async () => {
    vi.mocked(planBranchesApi.list).mockRejectedValue(new ApiError('Server error', 500))

    renderTab('feat-1')

    expect(await screen.findByText("Couldn't load branches")).toBeInTheDocument()
    expect(screen.queryByText('No open branches.')).not.toBeInTheDocument()
    expect(screen.queryByText('Select a branch to review its diff.')).not.toBeInTheDocument()

    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })
    fireEvent.click(screen.getByRole('button', { name: /retry|try again/i }))
    await waitFor(() => expect(screen.queryByText("Couldn't load branches")).not.toBeInTheDocument())
  })

  it('does not carry a refused create into the next New branch dialog', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })
    vi.mocked(planBranchesApi.create).mockRejectedValue(new ApiError('Name is taken', 409))

    renderTab()

    fireEvent.click(await screen.findByRole('button', { name: /New branch/i }))
    let dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByPlaceholderText(/checkout\/paywall-copy/i), {
      target: { value: 'checkout-v9' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: /^Create/ }))
    await waitFor(() => expect(planBranchesApi.create).toHaveBeenCalled())
    expect(await within(dialog).findByText(/Name is taken/)).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    const discard = screen.queryByRole('button', { name: 'Discard changes' })
    if (discard) fireEvent.click(discard)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /New branch/i }))
    dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByText(/Name is taken/)).not.toBeInTheDocument()
  })
})
