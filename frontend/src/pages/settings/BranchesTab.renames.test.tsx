import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { projectMembersApi } from '@/api/projectMembers'
import { trackerConfigApi } from '@/api/trackerConfig'
import { usersApi } from '@/api/users'
import type { PlanBranchDiffSummary } from '@/types'
import {
  clickMerge,
  confirmMerge,
  FEATURE,
  MAIN,
  makeBranch,
  makeSettings,
  makeTicket,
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

describe('BranchesTab', () => {
  it('warns before merging when the diff removes properties from main', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 1, changed: 0 },
      entries: [
        { entity_type: 'variable', kind: 'removed', name: 'variant', parent: null, changes: [] },
      ],
    })
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()

    // The confirm dialog lists the doomed variable; merge waits for consent.
    expect(await screen.findByText('Merge deletes properties from main')).toBeInTheDocument()
    expect(screen.getByText(/removes 1 property from main: variant/)).toBeInTheDocument()
    expect(planBranchesApi.merge).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Merge anyway' }))
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
  })

  /** A branch that renames a variable produces a removal AND an addition in the
   * diff, but the merge pairs them and renames main's row in place — nothing is
   * deleted, so nothing may be warned about and the two rows are one change.
   *
   * `paired` is the backend's `renames`, and it is the ONLY thing that decides:
   * the entries below deliberately keep a matching `source_name` on both sides
   * whether or not the pair is stated, because that is what this screen used to
   * pair on for itself. It cannot: the real rule also refuses a move onto a name
   * a staying main row holds, which a base-to-branch diff cannot see.
   *
   * Typed as the shared `PlanBranchDiffSummary` and nothing else: `renames` is a
   * field of that type, declared once in `types/branches.ts` and mirrored by the
   * generated client. A local structural twin of it used to live in
   * BranchesTab.tsx and this mock was typed against that — two exported shapes
   * with one name, which is the drift this wave argues against. */
  function mockRenamedVariableDiff(options: { behindBase?: boolean; paired?: boolean } = {}) {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    const diff: PlanBranchDiffSummary = {
      behind_base: options.behindBase ?? false,
      summary: { added: 1, removed: 1, changed: 0 },
      entries: [
        {
          entity_type: 'variable',
          kind: 'removed',
          name: 'variant',
          parent: null,
          changes: [],
          before: { name: 'variant', source_name: 'payload.variant' },
        },
        {
          entity_type: 'variable',
          kind: 'added',
          name: 'experiment_variant',
          parent: null,
          changes: [],
          after: { name: 'experiment_variant', source_name: 'payload.variant' },
        },
      ],
      renames: (options.paired ?? true)
        ? [
            {
              entity_type: 'variable',
              parent: null,
              removed_name: 'variant',
              added_name: 'experiment_variant',
            },
          ]
        : [],
    }
    vi.mocked(planBranchesApi.diff).mockResolvedValue(diff)
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)
  }

  it('shows a rename the backend paired as one row, not a removal and an addition', async () => {
    mockRenamedVariableDiff()

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))

    // One row, named for the row that survives, pointing at the name it took.
    expect(await screen.findByText('1 change')).toBeInTheDocument()
    expect(screen.getByText('Renamed')).toBeInTheDocument()
    expect(screen.getByText('→ experiment_variant')).toBeInTheDocument()
    // The scary half and the misleading half are both gone: nothing was removed
    // from the branch and nothing was created on it.
    expect(screen.queryByText('Removed')).not.toBeInTheDocument()
    expect(screen.queryByText('Added')).not.toBeInTheDocument()
  })

  it('reverts a paired rename through its removed half, so the row is kept', async () => {
    mockRenamedVariableDiff()
    vi.mocked(planBranchesApi.revert).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    fireEvent.click(await screen.findByText('variant'))
    fireEvent.click(await screen.findByRole('button', { name: /Undo this rename/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Undo rename' }))

    // The REMOVED half: that is the request the backend answers by moving the
    // name back onto the row. Sending the added half would delete the row and
    // cascade the observed values away.
    await waitFor(() =>
      expect(planBranchesApi.revert).toHaveBeenCalledWith('demo', 'feat-1', {
        entity_type: 'variable',
        name: 'variant',
        parent: null,
        field: null,
        entity_id: null,
      }),
    )
  })

  it('does not warn about a property the merge will rename rather than delete', async () => {
    mockRenamedVariableDiff()

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()

    // The plain confirm, not the deletion warning: the paired row keeps its
    // id, and with it the observed values, overrides and drift history the
    // warning is about.
    expect(await screen.findByText(/1 renamed\)\?/)).toBeInTheDocument()
    await confirmMerge()
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(screen.queryByText('Merge deletes properties from main')).not.toBeInTheDocument()
  })

  it('warns about a removal the backend did not pair, matching identities or not', async () => {
    mockRenamedVariableDiff({ paired: false })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()

    // Both entries carry `payload.variant`, which is exactly the shape this
    // screen used to pair for itself. The merge refuses the move — main already
    // holds `experiment_variant` — so `variant` really is deleted, and only the
    // backend can know that.
    expect(await screen.findByText('Merge deletes properties from main')).toBeInTheDocument()
    expect(screen.getByText(/removes 1 property from main: variant/)).toBeInTheDocument()
    expect(planBranchesApi.merge).not.toHaveBeenCalled()
  })

  it('trusts a stated pairing even while the branch is behind its base', async () => {
    mockRenamedVariableDiff({ behindBase: true })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await clickMerge()

    // Being behind used to force the warning on every removal, because the
    // pairing was inferred from a diff that cannot see main. The backend's
    // pairing already read main, so there is nothing left to be cautious about.
    await confirmMerge()
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(screen.queryByText('Merge deletes properties from main')).not.toBeInTheDocument()
  })

  it('counts a paired rename once in the strip, the ahead badge and the subtitle', async () => {
    // The three numbers describe one diff, so they have to agree. They did not:
    // the list dropped the paired addition and re-counted its own subtitle,
    // while the strip and the ahead badge went on reading the backend's raw
    // per-kind tally. One branch therefore said "↑2", "+1 added · −1 removed"
    // and "1 change" over a single Renamed row, all on one screen — and the red
    // "−1 removed" is exactly the false deletion signal the Renamed row exists
    // to remove.
    mockRenamedVariableDiff()

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))

    // The panel subtitle over the single Renamed row.
    expect(await screen.findByText('1 change')).toBeInTheDocument()
    // The list row's ahead badge: one change ahead, not two.
    expect(screen.getByText('↑1')).toBeInTheDocument()
    // The header strip: the rename is subtracted from both halves it was split
    // into, and named, so the drop is explained rather than silent.
    expect(screen.getByText('+0')).toBeInTheDocument()
    expect(screen.getByText('~0')).toBeInTheDocument()
    expect(screen.getByText('−0')).toBeInTheDocument()
    expect(screen.getByText('→1')).toBeInTheDocument()
    expect(screen.getByText('renamed')).toBeInTheDocument()
    // The counts that made the screen contradict itself.
    expect(screen.queryByText('+1')).not.toBeInTheDocument()
    expect(screen.queryByText('−1')).not.toBeInTheDocument()
    expect(screen.queryByText('↑2')).not.toBeInTheDocument()
  })

  it('leaves the renamed chip off a diff that renamed nothing', async () => {
    // The three counts are the strip every branch shows; a permanent "→0
    // renamed" would be noise on all of them. The chip is the explanation for a
    // drop, so it appears only when there is a drop.
    mockRenamedVariableDiff({ paired: false })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))

    // Nothing paired: the raw counts stand, and so does the "2 ahead".
    expect(await screen.findByText('+1')).toBeInTheDocument()
    expect(screen.getByText('−1')).toBeInTheDocument()
    expect(screen.getByText('↑2')).toBeInTheDocument()
    expect(screen.queryByText('renamed')).not.toBeInTheDocument()
  })

  it('offers to undo the rename the revert will really perform, not a restore', async () => {
    // The merge refuses this pairing because main independently grew its own
    // `experiment_variant` — that is what `renames: []` says here. The REVERT
    // asks a narrower, main-free question (`_row_renamed_from`), finds the
    // branch row still carrying `payload.variant`, and moves the name back onto
    // it: the addition the reviewer was looking at disappears and nothing is
    // restored. The dialog used to read the merge's "no" and promise a restore.
    mockRenamedVariableDiff({ paired: false })
    vi.mocked(planBranchesApi.revert).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    fireEvent.click(await screen.findByText('variant'))
    // The row still reads the merge's answer — it is a Removed row, because
    // that is what the merge will do with it — so the reviewer arrives at the
    // dialog expecting a restore. The dialog is where that is corrected.
    fireEvent.click(await screen.findByRole('button', { name: /Restore on this branch/i }))

    expect(
      await screen.findByText(/Undo the rename of variant to experiment_variant/),
    ).toBeInTheDocument()
    // The title and the label both change with it. (The title is asserted by
    // its absence: "Undo rename" is also the confirm label, so matching that
    // string by text would find two elements.)
    expect(screen.getByRole('button', { name: 'Undo rename' })).toBeInTheDocument()
    expect(screen.queryByText('Revert change')).not.toBeInTheDocument()
    // The promise the button cannot keep.
    expect(screen.queryByText(/photos are not restored/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Restore' })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Undo rename' }))
    await waitFor(() =>
      expect(planBranchesApi.revert).toHaveBeenCalledWith('demo', 'feat-1', {
        entity_type: 'variable',
        name: 'variant',
        parent: null,
        field: null,
        entity_id: null,
      }),
    )
  })

  it('keeps the restore wording for a removal no branch row answers to', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 1, changed: 0 },
      entries: [
        {
          entity_type: 'variable',
          kind: 'removed',
          name: 'variant',
          parent: null,
          changes: [],
          before: { name: 'variant', source_name: 'payload.variant' },
        },
        // A genuine addition: no `source_name` of its own, so it answers to
        // nothing and `_row_renamed_from` would find no row to move.
        {
          entity_type: 'variable',
          kind: 'added',
          name: 'cohort',
          parent: null,
          changes: [],
          after: { name: 'cohort', source_name: null },
        },
      ],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    fireEvent.click(await screen.findByText('variant'))
    fireEvent.click(await screen.findByRole('button', { name: /Restore on this branch/i }))

    // Nothing on the branch carries the removed row's identity, so this really
    // is a rebuild — including the photo loss it cannot undo.
    expect(await screen.findByText('Revert change')).toBeInTheDocument()
    expect(screen.getByText(/its photos are not restored/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Restore' })).toBeInTheDocument()
    expect(screen.queryByText(/Undo the rename/)).not.toBeInTheDocument()
  })

  it('offers no revert when two branch rows claim the identity, and says why', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    // The fixture models a diff payload, not live rows. Two live events with one
    // `source_name` under one type are as impossible as two such variables —
    // `uq_event_scan_identity` beside `uq_variable_project_source_name` — so
    // this shape now reaches the dialog only through data the key never
    // checked, and the dialog must still refuse it rather than guess:
    // `_row_renamed_from` raises a 409 rather than rename a sibling the
    // reviewer never looked at, so neither "Restore" nor "Undo rename" is true.
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 2, removed: 1, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'removed',
          name: 'promo_applied',
          parent: 'track',
          changes: [],
          before: { name: 'promo_applied', source_name: 'promo' },
        },
        {
          entity_type: 'event',
          kind: 'added',
          name: 'promo_code_applied',
          parent: 'track',
          changes: [],
          after: { name: 'promo_code_applied', source_name: 'promo' },
        },
        {
          entity_type: 'event',
          kind: 'added',
          name: 'promo_banner_applied',
          parent: 'track',
          changes: [],
          after: { name: 'promo_banner_applied', source_name: 'promo' },
        },
      ],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    fireEvent.click(await screen.findByText('promo_applied'))

    // No revert to click, and so no dialog offering "Try anyway" for a request
    // it has just said will be refused: the row says why, and names
    // the rows to fix by hand.
    const note = await screen.findByRole('note')
    expect(note).toHaveTextContent(/Can’t revert: 2 rows on this branch carry promo_applied’s scan identity/)
    expect(within(note).getByText('promo_banner_applied')).toBeInTheDocument()
    expect(within(note).getByText('promo_code_applied')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Restore on this branch/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try anyway' })).not.toBeInTheDocument()
    expect(planBranchesApi.revert).not.toHaveBeenCalled()
  })

  it('scopes the rename check to the parent, like the endpoint scopes its query', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    // Two events under DIFFERENT event types may share a `source_name`; only one
    // under THIS type can be the row that moved, which is why the endpoint joins
    // EventType and matches `data.parent`. Ignoring the scope here would call a
    // deletion under `track` a rename into a row under `screen`.
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 1, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'removed',
          name: 'promo_applied',
          parent: 'track',
          changes: [],
          before: { name: 'promo_applied', source_name: 'promo' },
        },
        {
          entity_type: 'event',
          kind: 'added',
          name: 'promo_viewed',
          parent: 'screen',
          changes: [],
          after: { name: 'promo_viewed', source_name: 'promo' },
        },
      ],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    fireEvent.click(await screen.findByText('promo_applied'))
    fireEvent.click(await screen.findByRole('button', { name: /Restore on this branch/i }))

    expect(await screen.findByText('Revert change')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Restore' })).toBeInTheDocument()
    expect(screen.queryByText(/Undo the rename/)).not.toBeInTheDocument()
  })

  it('links a merged branch to the tracker ticket the merge opened', async () => {
    mockBranchDetailQueries([MAIN, MERGED])
    vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([makeTicket()])

    renderTab('feat-merged')

    // The href is the whole point: without it the merge leaves no way to reach
    // the Jira issue it created.
    const link = await screen.findByRole('link', { name: /ENG-42/ })
    expect(link).toHaveAttribute('href', 'https://example.atlassian.net/browse/ENG-42')
    expect(link).toHaveAttribute('target', '_blank')
    expect(screen.getByText('Implementation ticket')).toBeInTheDocument()
    expect(screen.getByText('Implement checkout-v3')).toBeInTheDocument()
    expect(screen.getByText('Open')).toBeInTheDocument()
  })

  it('marks the ticket done once the tracker closed it', async () => {
    mockBranchDetailQueries([MAIN, MERGED])
    vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([
      makeTicket({ status: 'closed', closed_at: '2026-02-09T00:00:00Z' }),
    ])

    renderTab('feat-merged')

    expect(await screen.findByText('Done')).toBeInTheDocument()
    expect(screen.queryByText('Open')).not.toBeInTheDocument()
  })

  it('omits the ticket section entirely when the merge opened none', async () => {
    mockBranchDetailQueries([MAIN, MERGED])
    vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([])

    renderTab('feat-merged')

    await waitFor(() =>
      expect(planBranchesApi.listImplementationTickets).toHaveBeenCalledWith('demo', 'feat-merged'),
    )
    // No empty panel: a branch merged with no tracker configured is the norm.
    expect(screen.queryByText('Implementation ticket')).not.toBeInTheDocument()
    expect(screen.queryByText('Implementation tickets')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /ENG-42/ })).not.toBeInTheDocument()
  })

  it('does not ask for tickets before the branch has merged', async () => {
    mockBranchDetailQueries([MAIN, FEATURE])

    renderTab('feat-1')

    // A ticket only exists after a merge, so an open branch's list is provably
    // empty — spending a request on it would be pure waste.
    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(planBranchesApi.listImplementationTickets).not.toHaveBeenCalled()
  })
})

