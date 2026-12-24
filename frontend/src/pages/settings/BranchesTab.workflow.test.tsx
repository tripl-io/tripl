import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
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
  clickMerge,
  confirmMerge,
  FEATURE,
  MAIN,
  makeBranch,
  makeSettings,
  makeTrackerConfig,
  MERGED,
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

describe('BranchesTab', () => {
  it('preserves the merge workflow: approved branch exposes Merge to main', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    expect(await screen.findByText('No changes in this branch.')).toBeInTheDocument()
    expect(screen.getByText('0 changes')).toBeInTheDocument()
    const mergeBtn = await screen.findByRole('button', { name: /Merge to main/i })
    fireEvent.click(mergeBtn)
    // Never one click: the confirm names what lands on main.
    expect(await screen.findByText(/Merge 0 changes into main\?/)).toBeInTheDocument()
    expect(planBranchesApi.merge).not.toHaveBeenCalled()
    await confirmMerge()
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
  })

  it('switches the shell back to main when the active branch is merged', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)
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
                <Route path="/p/:slug/branches/:branchId" element={<BranchesTabRoute />} />
              </Routes>
            </BranchProvider>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    const active = screen.getByRole('status', { name: 'active branch' })
    expect(active).toHaveTextContent(FEATURE.id)

    await clickMerge()
    await confirmMerge()
    await waitFor(() => expect(active).toHaveTextContent('main'))
    expect(localStorage.getItem('tripl-branch:demo')).toBeNull()
  })

  it('preserves the transition workflow for non-approved statuses', async () => {
    const draftFeature = makeBranch({
      id: 'feat-2',
      name: 'gdpr-audit',
      kind: 'working',
      status: 'draft',
      created_by: 'u-priya',
    })
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, draftFeature], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.transition).mockResolvedValue({} as never)

    renderTab()

    fireEvent.click(await screen.findByText('gdpr-audit'))
    const submitBtn = await screen.findByRole('button', { name: 'Submit for review' })
    // The roster has loaded (the author's name resolves), so Submit on an
    // unstaffed branch asks who should review it first.
    await screen.findByText(/Opened by Priya S\./)
    fireEvent.click(submitBtn)
    expect(await screen.findByLabelText('Who should review this?')).toBeInTheDocument()
    expect(planBranchesApi.transition).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Submit without a reviewer' }))
    await waitFor(() =>
      expect(planBranchesApi.transition).toHaveBeenCalledWith('demo', 'feat-2', 'submit'),
    )
    expect(screen.queryByRole('button', { name: /Merge to main/i })).not.toBeInTheDocument()
  })

  it('adds the reviewer picked on Submit, then submits', async () => {
    const draftFeature = makeBranch({
      id: 'feat-2',
      name: 'gdpr-audit',
      kind: 'working',
      status: 'draft',
      created_by: 'u-priya',
    })
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, draftFeature], total: 2 })
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.addReviewer).mockResolvedValue({
      id: 'r-1',
      user_id: 'u-maya',
      created_at: '2026-01-03T00:00:00Z',
    })
    vi.mocked(planBranchesApi.transition).mockResolvedValue({} as never)

    renderTab('feat-2')

    const submitBtn = await screen.findByRole('button', { name: 'Submit for review' })
    await screen.findByText(/Opened by Priya S\./)
    fireEvent.click(submitBtn)
    const picker = await screen.findByLabelText('Who should review this?')
    expect(picker).toHaveFocus()
    // Cancel closes the prompt and sends nothing.
    fireEvent.click(within(picker.closest('form')!).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByLabelText('Who should review this?')).not.toBeInTheDocument()
    expect(planBranchesApi.transition).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Submit for review' }))
    fireEvent.change(await screen.findByLabelText('Who should review this?'), {
      target: { value: 'u-maya' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Add and submit' }))
    await waitFor(() =>
      expect(planBranchesApi.transition).toHaveBeenCalledWith('demo', 'feat-2', 'submit'),
    )
    expect(planBranchesApi.addReviewer).toHaveBeenCalledWith('demo', 'feat-2', 'u-maya')
  })

  it('submits at once when the branch already has a reviewer', async () => {
    const draftFeature = makeBranch({
      id: 'feat-2',
      name: 'gdpr-audit',
      kind: 'working',
      status: 'draft',
      created_by: 'u-priya',
    })
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, draftFeature], total: 2 })
    vi.mocked(planBranchesApi.get).mockResolvedValue({
      ...draftFeature,
      reviewers: [{ id: 'r-1', user_id: 'u-maya', created_at: '2026-01-01T00:00:00Z' }],
      approvals: [],
    })
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.transition).mockResolvedValue({} as never)

    renderTab('feat-2')

    await screen.findByRole('button', { name: 'Remove reviewer Maya R.' })
    fireEvent.click(screen.getByRole('button', { name: 'Submit for review' }))
    await waitFor(() =>
      expect(planBranchesApi.transition).toHaveBeenCalledWith('demo', 'feat-2', 'submit'),
    )
    expect(screen.queryByLabelText('Who should review this?')).not.toBeInTheDocument()
  })

  it('opens the create dialog from the New branch button', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })

    renderTab()

    fireEvent.click(await screen.findByRole('button', { name: /New branch/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('New branch')).toBeInTheDocument()
    expect(within(dialog).getByPlaceholderText(/checkout\/paywall-copy/i)).toBeInTheDocument()
    // What a branch is, before anyone creates one.
    expect(within(dialog).getByText(/private copy of the plan/)).toBeInTheDocument()
    expect(within(dialog).getByLabelText('Switch to this branch now')).toBeChecked()
  })

  it('opens the merge policy dialog and saves the settings', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })
    vi.mocked(branchSettingsApi.get).mockResolvedValue(
      makeSettings({ min_approvals: 1, block_self_approval: false }),
    )
    vi.mocked(branchSettingsApi.update).mockResolvedValue(
      makeSettings({ min_approvals: 2, block_self_approval: true }),
    )

    renderTab()

    fireEvent.click(await screen.findByRole('button', { name: /Merge policy/i }))
    const dialog = await screen.findByRole('dialog')
    const input = await within(dialog).findByLabelText('Required approvals')
    await waitFor(() => expect(input).toHaveValue(1))

    fireEvent.change(input, { target: { value: '2' } })
    const blockSelf = within(dialog).getByRole('checkbox', { name: 'Block self-approval' })
    expect(blockSelf).toHaveAccessibleDescription('Branch authors cannot approve their own branch.')
    fireEvent.click(blockSelf)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(branchSettingsApi.update).toHaveBeenCalledWith('demo', {
        min_approvals: 2,
        block_self_approval: true,
      }),
    )
  })

  it('shows an editor the merge policy read-only, as the owner-only PATCH requires', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN], total: 1 })
    renderTab(undefined, 'member')

    fireEvent.click(await screen.findByRole('button', { name: /Merge policy/i }))
    const dialog = await screen.findByRole('dialog')
    // Values to read, not a form of disabled controls (#237).
    expect(await within(dialog).findByText('Only an owner can change the merge policy.')).toBeInTheDocument()
    expect(within(dialog).getByText('Required approvals')).toBeInTheDocument()
    expect(within(dialog).queryByRole('spinbutton')).not.toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
  })

  it('offers a viewer no branch actions', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    renderTab(FEATURE.id, 'viewer')

    expect(await screen.findByRole('note')).toHaveTextContent(/viewer role/)
    await screen.findByRole('link', { name: 'View events on this branch' })
    expect(screen.queryByRole('button', { name: /New branch/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'New event on this branch' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete branch' })).not.toBeInTheDocument()
    // Anchored: a list row's name carries its "Approved" status chip.
    expect(
      screen.queryByRole('button', { name: /^(Approve|Request changes|Merge to main)\b/ }),
    ).not.toBeInTheDocument()
  })

  it('shows the approvals chip against the required quota', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.get).mockResolvedValue({
      ...FEATURE,
      reviewers: [],
      approvals: [{ user_id: 'u-1', approved_at: '2026-01-01T00:00:00Z', stale: false, lost_access: false }],
    })
    vi.mocked(branchSettingsApi.get).mockResolvedValue(makeSettings({ min_approvals: 2 }))

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    expect(await screen.findByText('Approvals 1/2')).toBeInTheDocument()
  })

  // The bug this pins: the chip used to count approval ROWS, so this exact
  // fixture rendered a green "Approvals 1/1" while the merge endpoint scored
  // the branch at current=0 and refused with insufficient_approvals. The chip
  // has to agree with the gate, or the Approve button looks broken.
  it('excludes a stale approval from the quota and labels it', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.get).mockResolvedValue({
      ...FEATURE,
      reviewers: [],
      approvals: [{ user_id: 'u-1', approved_at: '2026-01-01T00:00:00Z', stale: true, lost_access: false }],
    })
    vi.mocked(branchSettingsApi.get).mockResolvedValue(makeSettings({ min_approvals: 1 }))

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    expect(await screen.findByText(/Approvals 0\/1/)).toBeInTheDocument()
    expect(screen.getByText(/1 stale/)).toBeInTheDocument()
  })

  // An approval whose holder was removed or demoted to viewer no longer counts
  // at the merge gate; the chip must not show a green 2/2 the merge refuses.
  it('excludes an approval whose holder lost access from the quota', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.get).mockResolvedValue({
      ...FEATURE,
      reviewers: [],
      approvals: [
        { user_id: 'u-1', approved_at: '2026-01-01T00:00:00Z', stale: false, lost_access: false },
        { user_id: 'u-2', approved_at: '2026-01-01T00:00:00Z', stale: false, lost_access: true },
      ],
    })
    vi.mocked(branchSettingsApi.get).mockResolvedValue(makeSettings({ min_approvals: 2 }))

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    expect(await screen.findByText(/Approvals 1\/2/)).toBeInTheDocument()
    expect(screen.getByText(/1 without access/)).toBeInTheDocument()
    expect(screen.getByText(/\(no access\)/)).toBeInTheDocument()
  })

  it('explains an insufficient-approvals merge rejection', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    const error = new ApiError('409 Conflict', 409)
    error.detail = { insufficient_approvals: { required: 2, current: 1 } }
    vi.mocked(planBranchesApi.merge).mockRejectedValue(error)

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()
    await confirmMerge()

    expect(
      await screen.findByText('Not enough approvals to merge: 1 of 2 required.'),
    ).toBeInTheDocument()
  })

  it('explains a merge rejection when plan entities on main changed', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: true,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [
        { entity_type: 'event', kind: 'added', name: 'checkout', parent: 'track', changes: [] },
      ],
    })
    const error = new ApiError('409 Conflict', 409)
    error.detail = { branch_behind_base: true }
    vi.mocked(planBranchesApi.merge).mockRejectedValue(error)

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()
    await confirmMerge()

    expect(
      await screen.findByText(/main changed the same entities.*Update the branch from main/i),
    ).toBeInTheDocument()
  })

  // The decoder knew five payload shapes by key and fell through on anything
  // else. api/client.ts promotes only a STRING `detail` into ApiError.message,
  // so an object one leaves the message as the literal "409 Conflict" and parks
  // the body on `error.detail` — a reviewer got a status line and no
  // instruction. Both payloads below carry the backend's own wording in
  // `message` and neither had an arm: `merge_constraint_violation` is new
  // and `incomplete_base_snapshot` had been in the same hole all
  // along.
  const undecoded409s: Array<[string, Record<string, unknown>, RegExp]> = [
    [
      'a constraint the merge would break on main',
      {
        merge_constraint_violation: true,
        message:
          'Merging this branch would break a uniqueness rule on main — most often ' +
          'two rows ending up with the same name or the same scan identity. Rename ' +
          'the clashing entity on the branch and merge again.',
      },
      /uniqueness rule on main/,
    ],
    [
      'a branch predating the complete merge baseline',
      {
        incomplete_base_snapshot: true,
        message:
          'This branch predates the complete merge baseline. Recreate it from ' +
          'current main before merging.',
      },
      /predates the complete merge baseline/,
    ],
  ]

  it.each(undecoded409s)('reads the merge gate its own words for %s', async (_label, detail, expected) => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    const error = new ApiError('409 Conflict', 409)
    error.detail = detail
    vi.mocked(planBranchesApi.merge).mockRejectedValue(error)

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()
    await confirmMerge()

    expect(await screen.findByText(expected)).toBeInTheDocument()
    // The bare status line is what the reviewer used to be left holding.
    expect(screen.queryByText('409 Conflict')).not.toBeInTheDocument()
  })

  it('keeps the hand-written wording for a shape that has one, message or not', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: true,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    // Pins the ORDER the generic arm has to sit in. A `message` also travels on
    // payloads the five arms above already word for this page's own vocabulary;
    // reading it first would silently replace all five with backend prose.
    const error = new ApiError('409 Conflict', 409)
    error.detail = { branch_behind_base: true, message: 'Raw backend prose.' }
    vi.mocked(planBranchesApi.merge).mockRejectedValue(error)

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()
    await confirmMerge()

    expect(
      await screen.findByText(/main changed the same entities.*Update the branch from main/i),
    ).toBeInTheDocument()
    expect(screen.queryByText('Raw backend prose.')).not.toBeInTheDocument()
  })

})
