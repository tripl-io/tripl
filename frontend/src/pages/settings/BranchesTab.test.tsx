import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { projectMembersApi } from '@/api/projectMembers'
import { trackerConfigApi } from '@/api/trackerConfig'
import { usersApi } from '@/api/users'
import {
  FEATURE,
  MAIN,
  makeBranch,
  makeSettings,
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

describe('BranchesTab', () => {
  it('renders the page head and a branches list panel', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })

    renderTab()

    expect(await screen.findByText('Plan branches')).toBeInTheDocument()
    expect(
      screen.getByText('version control for your schema', { exact: false }),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /New branch/i })).toBeInTheDocument()
    // List row renders once the branches query resolves.
    expect(await screen.findByText('checkout-v2')).toBeInTheDocument()
    // "main" appears in the list row and the detail header.
    expect(screen.getAllByText('main').length).toBeGreaterThan(0)
    expect(screen.getByText('production')).toBeInTheDocument()
  })

  it('keeps merged branches out of the active list, behind their own tab', async () => {
    mockBranchDetailQueries([MAIN, FEATURE, MERGED])

    renderTab()

    // Active by default: the in-flight branch is listed, the merged one is not.
    // Scoped to the list: main's pane names the last merged branch.
    expect(await screen.findByText('checkout-v2')).toBeInTheDocument()
    const list = screen.getByRole('region', { name: 'Branches' })
    expect(within(list).queryByText('checkout-v3')).not.toBeInTheDocument()
    // main is status 'merged' but kind 'main' — it must stay on the active tab,
    // or the base branch disappears from the list a status-only filter produces.
    expect(screen.getAllByText('main').length).toBeGreaterThan(0)

    // Counts are on the tabs themselves: main is listed but is not open work,
    // so one open branch and one closed.
    expect(screen.getByRole('button', { name: 'Open 1' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Closed 1' }))

    expect(await within(list).findByText('checkout-v3')).toBeInTheDocument()
    expect(within(list).queryByText('checkout-v2')).not.toBeInTheDocument()
  })

  it('opens on the merged tab when the route points at a merged branch', async () => {
    mockBranchDetailQueries([MAIN, FEATURE, MERGED])

    // A deep link (a bookmark, or an alert's "view branch") must not land on a
    // tab that cannot show the branch it selected.
    renderTab('feat-merged')

    // Two matches on purpose: the list row and the detail header — which is
    // itself the proof the row is rendered rather than only the detail pane.
    expect((await screen.findAllByText('checkout-v3')).length).toBeGreaterThan(1)
    expect(screen.getByRole('button', { name: 'Closed 1' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })

  it('resolves the creator id to the user name in the list row and detail header', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    renderTab()

    // List row subtitle shows the resolved name, never the raw user id.
    expect(await screen.findByText(/Maya R\. ·/)).toBeInTheDocument()

    fireEvent.click(await screen.findByText('checkout-v2'))
    expect(await screen.findByText(/Opened by Maya R\. ·/)).toBeInTheDocument()
    expect(screen.queryByText(/u-maya/)).not.toBeInTheDocument()
  })

  it('falls back to the user email when the creator has no name', async () => {
    vi.mocked(usersApi.list).mockResolvedValue([
      makeUser({ id: 'u-mail', email: 'dev@example.com', name: null }),
    ])
    const feature = makeBranch({
      id: 'feat-3',
      name: 'email-only',
      kind: 'working',
      status: 'draft',
      created_by: 'u-mail',
    })
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, feature], total: 2 })

    renderTab()

    expect(await screen.findByText(/dev@example\.com ·/)).toBeInTheDocument()
  })

  it("shows 'unknown' when the creator is missing from the roster", async () => {
    const feature = makeBranch({
      id: 'feat-4',
      name: 'orphaned',
      kind: 'working',
      status: 'draft',
      created_by: 'u-gone',
    })
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, feature], total: 2 })

    renderTab()

    expect(await screen.findByText(/unknown ·/)).toBeInTheDocument()
    expect(screen.queryByText(/u-gone/)).not.toBeInTheDocument()
  })

  it('shows the default-branch empty state when main is selected', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })

    renderTab()

    expect(await screen.findByText(/every change merges here/i)).toBeInTheDocument()
  })

  it('renders the real diff with tone-coded counts and per-change rows for a feature branch', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: true,
      summary: { added: 2, removed: 1, changed: 1 },
      entries: [
        {
          entity_type: 'event',
          kind: 'added',
          name: 'checkout_address_autofilled',
          parent: null,
          changes: ['New event'],
          field_changes: [],
          before: null,
          after: { name: 'checkout_address_autofilled', status: 'active' },
        },
        {
          entity_type: 'event',
          kind: 'changed',
          name: 'payment_failed',
          parent: null,
          changes: ['Added field error_code'],
          field_changes: [],
          before: null,
          after: null,
        },
        {
          entity_type: 'event',
          kind: 'removed',
          name: 'promo_code_invalid',
          parent: null,
          changes: [],
          field_changes: [],
          before: { name: 'promo_code_invalid', status: 'deprecated' },
          after: null,
        },
      ],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))

    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(await screen.findByText('+2')).toBeInTheDocument()
    expect(screen.getByText('~1')).toBeInTheDocument()
    expect(screen.getByText('−1')).toBeInTheDocument()
    // A yes/no, not "↓ 1 behind". This conflicts answer carries no
    // overlap count, so the note never calls the merge safe.
    expect(screen.getByText(/Main has newer changes since this branch was created/)).toBeInTheDocument()
    expect(screen.queryByText(/safe to merge/)).not.toBeInTheDocument()

    expect(screen.getByText('checkout_address_autofilled')).toBeInTheDocument()
    expect(screen.getByText('payment_failed')).toBeInTheDocument()
    expect(screen.getByText('Added')).toBeInTheDocument()
    expect(screen.getByText('Modified')).toBeInTheDocument()
    expect(screen.getByText('Removed')).toBeInTheDocument()
  })

  it('heads a single-change branch "1 change", not "1 changes"', async () => {
    // A branch that renames one field is the ordinary case, not a corner: the
    // Changes panel is the first thing a reviewer opens, and it read
    // "Changes / 1 changes". Same defect the Scans list shipped as "1 scans"
    // — `countOf` exists so this is not the fourth hand-rolled copy.
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 1 },
      entries: [
        {
          entity_type: 'event',
          kind: 'changed',
          name: 'payment_failed',
          parent: null,
          changes: ['Added field error_code'],
          field_changes: [],
          before: null,
          after: null,
        },
      ],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))
    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))

    expect(await screen.findByText('1 change')).toBeInTheDocument()
    expect(screen.queryByText('1 changes')).not.toBeInTheDocument()
  })

  it('selects the branch named in the route without a click', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    // A shared link lands straight on the branch's review — no main detour.
    renderTab('feat-1')

    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(await screen.findByText('No changes in this branch.')).toBeInTheDocument()
    expect(screen.queryByText(/every change merges here/i)).not.toBeInTheDocument()
  })

  it('renders the comment author name instead of an anonymous comment', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([
      {
        id: 'comment-1',
        branch_id: 'feat-1',
        parent_id: null,
        user_id: 'u-priya',
        body: 'Please rename this event.',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      },
    ])

    renderTab('feat-1')

    expect(await screen.findByText('Please rename this event.')).toBeInTheDocument()
    expect(await screen.findByText(/Priya S\./)).toBeInTheDocument()
  })

  it('answers a review remark in place instead of starting a second one', async () => {
    // PlanBranchComment has carried parent_id all along and the service has
    // validated it; the panel simply never posted one.
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([
      {
        id: 'comment-1',
        branch_id: 'feat-1',
        parent_id: null,
        user_id: 'u-priya',
        body: 'Please rename this event.',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      },
    ])
    vi.mocked(planBranchesApi.createComment).mockResolvedValue({} as never)

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: 'reply' }))
    fireEvent.change(screen.getByLabelText('Write a comment'), {
      target: { value: 'Renamed on the branch.' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Reply' }))

    await waitFor(() =>
      expect(planBranchesApi.createComment).toHaveBeenCalledWith(
        'demo',
        'feat-1',
        'Renamed on the branch.',
        'comment-1',
      ),
    )
  })

  it('breaks a changed collection down per member instead of dumping JSON', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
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
          changes: ['field_values: 1 added, 1 changed'],
          field_changes: [
            {
              field: 'field_values',
              before: [{ field_name: 'currency', value: 'USD', is_authored: true }],
              after: [
                { field_name: 'currency', value: 'EUR', is_authored: true },
                { field_name: 'method', value: 'card', is_authored: true },
              ],
              items: [
                {
                  key: 'currency',
                  kind: 'changed',
                  before: { value: 'USD', is_authored: true },
                  after: { value: 'EUR', is_authored: true },
                },
                {
                  key: 'method',
                  kind: 'added',
                  before: null,
                  after: { value: 'card', is_authored: true },
                },
              ],
            },
          ],
          before: null,
          after: null,
        },
      ],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /purchase/i, expanded: false }))

    // Each changed member is named and shown with its own before → after …
    expect(await screen.findByText('currency')).toBeInTheDocument()
    expect(screen.getByText('method')).toBeInTheDocument()
    expect(screen.getByText(/value: USD/)).toBeInTheDocument()
    expect(screen.getByText(/value: EUR/)).toBeInTheDocument()
    // … and no JSON blob of the whole collection is rendered.
    expect(screen.queryByText(/"field_name"/)).not.toBeInTheDocument()
  })

  it('reverts a single changed field after the reviewer confirms', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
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
          changes: ["description: '' → 'edited'"],
          field_changes: [{ field: 'description', before: '', after: 'edited', items: [] }],
          before: null,
          after: null,
        },
      ],
    })
    vi.mocked(planBranchesApi.revert).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /purchase/i, expanded: false }))
    fireEvent.click(await screen.findByRole('button', { name: /Revert description/i }))

    // Reverting is destructive to branch work, so it waits for consent.
    expect(planBranchesApi.revert).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: 'Revert' }))

    await waitFor(() =>
      expect(planBranchesApi.revert).toHaveBeenCalledWith('demo', 'feat-1', {
        entity_type: 'event',
        name: 'purchase',
        parent: 'track',
        field: 'description',
        entity_id: 'ev-1',
      }),
    )
  })

  it('restores an entity the branch deleted', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 1, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'removed',
          name: 'legacy_event',
          parent: 'track',
          entity_id: 'ev-old',
          changes: [],
          field_changes: [],
          before: { name: 'legacy_event' },
          after: null,
        },
      ],
    })

    vi.mocked(planBranchesApi.revert).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /legacy_event/i, expanded: false }))

    // The row links to the copy that survives on main — the branch has none.
    expect(await screen.findByRole('link', { name: /Open on main/i })).toHaveAttribute(
      'href',
      '/p/demo/events/all/ev-old',
    )

    fireEvent.click(screen.getByRole('button', { name: /Restore on this branch/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Restore' }))

    await waitFor(() =>
      expect(planBranchesApi.revert).toHaveBeenCalledWith('demo', 'feat-1', {
        entity_type: 'event',
        name: 'legacy_event',
        parent: 'track',
        field: null,
        entity_id: 'ev-old',
      }),
    )
  })

})
