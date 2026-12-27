import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { ApiError } from '@/api/client'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { projectMembersApi } from '@/api/projectMembers'
import { trackerConfigApi } from '@/api/trackerConfig'
import { usersApi } from '@/api/users'
import type { PlanBranchConflicts } from '@/types'
import { at } from '@/test/at'
import {
  clickMerge,
  confirmMerge,
  FEATURE,
  MAIN,
  makeBranch,
  makeSettings,
  makeTicket,
  makeTrackerConfig,
  makeUser,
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
  const CONFLICTED: PlanBranchConflicts = {
    entities: [
      {
        entity_type: 'event_type',
        name: 'checkout',
        label: 'checkout',
        added_on_both: false,
        fields: [
          {
            field: 'description',
            base: 'old',
            ours: 'main edit',
            theirs: 'branch edit',
            choice: null,
            dependents: 0,
            main_value_hash: 'h-checkout-desc',
          },
        ],
      },
    ],
    unresolved_count: 1,
  }

  it('reads the row badges from one counted list, not one diff per branch', async () => {
    const other = {
      ...makeBranch({ id: 'feat-o', name: 'other-work', kind: 'working', status: 'draft' }),
      ahead: 4,
      behind_base: true,
    }
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE, other], total: 3 })

    renderTab('feat-1')

    await waitFor(() =>
      expect(planBranchesApi.list).toHaveBeenCalledWith('demo', { include_diff_counts: true }),
    )
    expect(await screen.findByText('↑4')).toBeInTheDocument()
    expect(screen.getByText('4 changes ahead of main')).toBeInTheDocument()
    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(planBranchesApi.diff).not.toHaveBeenCalledWith('demo', 'feat-o')
  })

  it('marks the selected branch row as the current one', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })

    renderTab('feat-1')

    const row = await screen.findByRole('button', { name: /checkout-v2/ })
    expect(row).toHaveAttribute('aria-current', 'true')
    expect(screen.getByRole('button', { name: /^main/ })).not.toHaveAttribute('aria-current')
  })

  it("refreshes main's plan caches and the conflicts after a merge", async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)
    const invalidate = vi.spyOn(QueryClient.prototype, 'invalidateQueries')

    renderTab('feat-1')

    await clickMerge()
    await confirmMerge()
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
    await waitFor(() => {
      const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
      for (const key of [
        ['eventTypes', 'demo'],
        ['variables', 'demo'],
        ['events', 'demo'],
        ['event', 'demo'],
        ['eventTags', 'demo'],
        ['eventHistory', 'demo'],
        ['metaFields', 'demo'],
        ['relations', 'demo'],
        ['planRevisions', 'demo'],
        ['planBranchConflicts', 'demo', 'feat-1'],
        ['planBranchCounts', 'demo'],
      ]) {
        expect(keys).toContainEqual(key)
      }
    })
  })

  it('does not merge when the reviewer cancels the confirm', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })

    renderTab('feat-1')

    await clickMerge()
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(planBranchesApi.merge).not.toHaveBeenCalled()
  })

  it('asks before closing a branch', async () => {
    const draft = makeBranch({ id: 'feat-d', name: 'draft-work', kind: 'working', status: 'draft' })
    mockBranchDetailQueries([MAIN, draft])
    vi.mocked(planBranchesApi.transition).mockResolvedValue({} as never)

    renderTab('feat-d')

    // "Close branch", not a bare "Close" that read as closing the panel.
    const closeButton = await screen.findByRole('button', { name: 'Close branch' })
    expect(screen.queryByRole('button', { name: 'Close' })).toBeNull()
    fireEvent.click(closeButton)
    expect(planBranchesApi.transition).not.toHaveBeenCalled()
    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close branch' }))
    await waitFor(() =>
      expect(planBranchesApi.transition).toHaveBeenCalledWith('demo', 'feat-d', 'close'),
    )
  })

  it('refetches the conflicts a merge was refused over, so "below" has them', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    // Empty when the panel first loaded; main has since gained a conflicting edit.
    vi.mocked(planBranchesApi.getConflicts)
      .mockResolvedValueOnce({ entities: [], unresolved_count: 0 })
      .mockResolvedValue(CONFLICTED)
    const error = new ApiError('409 Conflict', 409)
    error.detail = { unresolved_field_conflicts: [{ entity: 'checkout', field: 'description' }] }
    vi.mocked(planBranchesApi.merge).mockRejectedValue(error)

    renderTab('feat-1')

    await waitFor(() => expect(planBranchesApi.getConflicts).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('Conflicts')).not.toBeInTheDocument()

    await clickMerge()
    await confirmMerge()

    expect(
      await screen.findByText('Merge blocked: resolve the field conflicts below first.'),
    ).toBeInTheDocument()
    expect(await screen.findByText('Conflicts')).toBeInTheDocument()
    expect(screen.getByText('1 unresolved')).toBeInTheDocument()
  })

  it('names the sides of a conflict and says which one is chosen', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({
      ...CONFLICTED,
      entities: [
        {
          ...at(CONFLICTED.entities, 0),
          fields: [{ ...at(at(CONFLICTED.entities, 0).fields, 0), choice: 'theirs' }],
        },
      ],
      unresolved_count: 0,
    })
    vi.mocked(planBranchesApi.saveResolution).mockRejectedValue(new ApiError('Forbidden', 403))

    renderTab('feat-1')

    expect(await screen.findByText('This branch:')).toBeInTheDocument()
    expect(screen.getByText('Main now:')).toBeInTheDocument()
    expect(screen.getByText('Was:')).toBeInTheDocument()
    expect(screen.getByText("Resolved: this branch's value")).toBeInTheDocument()
    const branchSide = screen.getByRole('button', { name: 'Keep this branch' })
    const mainSide = screen.getByRole('button', { name: 'Take main' })
    expect(branchSide).toHaveAttribute('aria-pressed', 'true')
    expect(mainSide).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByText(/\bours\b|\btheirs\b/)).not.toBeInTheDocument()

    fireEvent.click(mainSide)

    // The entity's own type, not a hard-coded 'event_type'.
    await waitFor(() =>
      expect(planBranchesApi.saveResolution).toHaveBeenCalledWith('demo', 'feat-1', {
        entity_type: 'event_type',
        entity_name: 'checkout',
        field_name: 'description',
        choice: 'ours',
        main_value_hash: 'h-checkout-desc',
      }),
    )
    // A failed save used to leave the buttons as they were and say nothing.
    expect(await screen.findByText('Could not save the choice for checkout: Forbidden')).toBeInTheDocument()
  })

  it('does not compute conflicts for a landed branch', async () => {
    mockBranchDetailQueries([MAIN, MERGED])

    renderTab('feat-merged')

    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-merged'))
    expect(planBranchesApi.getConflicts).not.toHaveBeenCalled()
  })

  it('holds the delete button while it runs and shows a failed delete', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    let rejectDelete: (error: unknown) => void = () => {}
    vi.mocked(planBranchesApi.delete).mockImplementation(
      () =>
        new Promise<never>((_resolve, reject) => {
          rejectDelete = reject
        }),
    )

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: 'Delete branch' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(screen.getByRole('button', { name: 'Delete branch' })).toBeDisabled())
    rejectDelete(new ApiError('Branch is protected', 409))

    expect(
      await screen.findByText('Could not delete the branch: Branch is protected'),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete branch' })).toBeEnabled()
    expect(planBranchesApi.delete).toHaveBeenCalledTimes(1)
  })

  it('leaves a deleted branch for main, and says so', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.delete).mockResolvedValue(undefined as never)
    const success = vi.spyOn(toast, 'success')

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: 'Delete branch' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))

    expect(await screen.findByText(/every change merges here/i)).toBeInTheDocument()
    expect(success).toHaveBeenCalledWith(expect.stringContaining('checkout-v2'))
  })

  it('offers no delete on a merged branch', async () => {
    mockBranchDetailQueries([MAIN, MERGED])

    renderTab('feat-merged')

    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-merged'))
    // The detail header's status chip and the list row's.
    expect((await screen.findAllByText('Merged')).length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: 'Delete branch' })).not.toBeInTheDocument()
  })

  it('says a branch in the URL is gone instead of showing main', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })

    renderTab('feat-gone')

    expect(await screen.findByText('Branch not found')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to main' })).toHaveAttribute(
      'href',
      '/p/demo/branches',
    )
    expect(screen.queryByText(/every change merges here/i)).not.toBeInTheDocument()
  })

  it('waits for the tracker ticket the merge worker is still creating', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)
    vi.mocked(trackerConfigApi.get).mockResolvedValue(makeTrackerConfig({ enabled: true }))
    // The worker has not written the row when the panel first asks.
    vi.mocked(planBranchesApi.listImplementationTickets)
      .mockResolvedValueOnce([])
      .mockResolvedValue([makeTicket({ branch_id: 'feat-1' })])

    renderTab('feat-1')

    await clickMerge()
    await confirmMerge()

    expect(
      await screen.findByText('Creating the tracker ticket for this merge…'),
    ).toBeInTheDocument()
    const link = await screen.findByRole('link', { name: /ENG-42/ }, { timeout: 6000 })
    expect(link).toHaveAttribute('href', 'https://example.atlassian.net/browse/ENG-42')
  })

  it('does not offer the author a live Approve when self-approval is blocked', async () => {
    const own = makeBranch({
      id: 'feat-own',
      name: 'my-work',
      kind: 'working',
      status: 'ready_for_review',
      created_by: 'owner-1',
    })
    mockBranchDetailQueries([MAIN, own])
    vi.mocked(branchSettingsApi.get).mockResolvedValue(makeSettings({ block_self_approval: true }))

    renderTab('feat-own')

    expect(await screen.findByText('No changes in this branch.')).toBeInTheDocument()
    const approve = await screen.findByRole('button', { name: 'Approve' })
    // The reason is written next to the button, where a `title` on a disabled
    // button never showed (#237), and the button points at it.
    const reason = await screen.findByText("Authors can't approve their own branch (merge policy).")
    await waitFor(() => expect(approve).toBeDisabled())
    expect(approve.getAttribute('aria-describedby')).toBe(reason.parentElement?.id)
  })

  it('keeps expanded rows open when a row above them is reverted', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    const beta = {
      entity_type: 'event' as const,
      kind: 'changed' as const,
      name: 'beta_event',
      parent: 'track',
      changes: ['owner changed'],
      field_changes: [{ field: 'owner', before: 'a', after: 'b', items: [] }],
    }
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 2 },
      entries: [
        {
          entity_type: 'event',
          kind: 'changed',
          name: 'alpha_event',
          parent: 'track',
          changes: ['title changed'],
          field_changes: [{ field: 'title', before: 'x', after: 'y', items: [] }],
        },
        beta,
      ],
    })
    vi.mocked(planBranchesApi.revert).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 1 },
      entries: [beta],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /beta_event/ }))
    fireEvent.click(screen.getByRole('button', { name: /alpha_event/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Revert title' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Revert' }))

    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /alpha_event/ })).not.toBeInTheDocument(),
    )
    expect(screen.getByRole('button', { name: /beta_event/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    )
    // The revert answered with the resulting diff; no second diff request.
    expect(planBranchesApi.diff).toHaveBeenCalledTimes(1)
  })

  it('labels the before and after of a field change for assistive tech', async () => {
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
          changes: ['currency changed'],
          field_changes: [{ field: 'currency', before: 'USD', after: 'EUR', items: [] }],
        },
      ],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /purchase/, expanded: false }))
    expect(screen.getByText('before:')).toBeInTheDocument()
    expect(screen.getByText('after:')).toBeInTheDocument()
    expect(screen.getByText('USD')).toBeInTheDocument()
    expect(screen.getByText('EUR')).toBeInTheDocument()
  })

  it('shows what the branch is for, who approved it and who reviews it', async () => {
    const described = { ...FEATURE, description: 'Adds the checkout v2 events.' }
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, described], total: 2 })
    vi.mocked(planBranchesApi.get).mockResolvedValue({
      ...described,
      reviewers: [{ id: 'r-1', user_id: 'u-priya', created_at: '2026-01-01T00:00:00Z' }],
      approvals: [{ user_id: 'u-maya', approved_at: '2026-01-02T00:00:00Z', stale: true, lost_access: false }],
    })
    vi.mocked(planBranchesApi.addReviewer).mockResolvedValue({
      id: 'r-2',
      user_id: 'u-maya',
      created_at: '2026-01-03T00:00:00Z',
    })

    renderTab('feat-1')

    expect(await screen.findByText('Adds the checkout v2 events.')).toBeInTheDocument()
    expect(await screen.findByText(/Approved by/)).toHaveTextContent('Approved by Maya R. (stale)')
    expect(screen.getByText('Priya S.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove reviewer Priya S.' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Add reviewer' }))
    fireEvent.change(screen.getByLabelText('Reviewer to add'), { target: { value: 'u-maya' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))

    await waitFor(() =>
      expect(planBranchesApi.addReviewer).toHaveBeenCalledWith('demo', 'feat-1', 'u-maya'),
    )
  })

  it('offers only project members as reviewers', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.get).mockResolvedValue({ ...FEATURE, reviewers: [], approvals: [] })
    // Priya is on the instance roster but not a member of this project.
    vi.mocked(projectMembersApi.list).mockResolvedValue([
      {
        user_id: 'u-maya',
        name: 'Maya R.',
        email: 'maya@example.com',
        role: 'editor',
        added_at: '2026-01-01T00:00:00Z',
      },
    ])

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: 'Add reviewer' }))
    const picker = screen.getByLabelText('Reviewer to add')
    expect(within(picker).getByRole('option', { name: 'Maya R.' })).toBeInTheDocument()
    expect(within(picker).queryByRole('option', { name: 'Priya S.' })).toBeNull()
    expect(projectMembersApi.list).toHaveBeenCalledWith('demo', expect.anything())
  })

  it('also offers instance owners, who hold no member row, once each', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.get).mockResolvedValue({ ...FEATURE, reviewers: [], approvals: [] })
    vi.mocked(usersApi.list).mockResolvedValue([
      ...USERS,
      makeUser({ id: 'u-boss', name: 'Boss K.', email: 'boss@example.com', role: 'owner' }),
      makeUser({ id: 'u-maya', name: 'Maya R.', email: 'maya@example.com', role: 'owner' }),
    ])
    vi.mocked(projectMembersApi.list).mockResolvedValue([
      {
        user_id: 'u-maya',
        name: 'Maya R.',
        email: 'maya@example.com',
        role: 'editor',
        added_at: '2026-01-01T00:00:00Z',
      },
    ])

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: 'Add reviewer' }))
    const picker = screen.getByLabelText('Reviewer to add')
    expect(await within(picker).findByRole('option', { name: 'Boss K.' })).toBeInTheDocument()
    expect(within(picker).getAllByRole('option', { name: 'Maya R.' })).toHaveLength(1)
    expect(within(picker).queryByRole('option', { name: 'Priya S.' })).toBeNull()
  })

})
