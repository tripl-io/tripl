import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { metaFieldsApi } from '@/api/metaFields'
import { planBranchesApi } from '@/api/planBranches'
import { projectMembersApi } from '@/api/projectMembers'
import { trackerConfigApi } from '@/api/trackerConfig'
import { usersApi } from '@/api/users'
import { expectNoAxeViolations } from '@/test/axe'
import {
  clickMerge,
  confirmMerge,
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

describe('BranchesTab', () => {
  it('offers authoring on the branch you are reviewing, and not on a merged one', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 0 },
      entries: [],
    })

    const { unmount } = renderTab('feat-1')

    expect(await screen.findByRole('link', { name: 'New event on this branch' })).toHaveAttribute(
      'href',
      '/p/demo/events/all/new?branch=feat-1',
    )
    // One explicit "work on this branch" action, which carries the branch.
    expect(screen.getByRole('link', { name: 'Work on this branch' })).toHaveAttribute(
      'href',
      '/p/demo/events?branch=feat-1',
    )
    unmount()

    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, MERGED], total: 2 })
    vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([])
    renderTab('feat-merged')

    await screen.findByText('No changes in this branch.')
    expect(screen.queryByRole('link', { name: 'New event on this branch' })).not.toBeInTheDocument()
  })

  it('reads a created event as a table, not as middot-joined prose', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'added',
          name: 'se_spot_forecast_profile_confirm',
          parent: 'se',
          entity_id: 'ev-9',
          changes: [],
          // An event created on a branch has no field_changes at all, so the
          // full state below is its whole detail view.
          field_changes: [],
          before: null,
          after: {
            name: 'se_spot_forecast_profile_confirm',
            field_values: [
              { field_name: 'action', value: 'confirm', is_authored: true },
              { field_name: 'category', value: 'spot', is_authored: false },
              {
                field_name: 'property',
                value:
                  '{"from_profile": "${property.forecast_profile}", "mode": "${property.mode}"}',
                is_authored: true,
              },
            ],
          },
        },
      ],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /se_spot_forecast_profile_confirm/i, expanded: false }))

    const table = await screen.findByRole('table')
    expect(within(table).getByRole('columnheader', { name: 'Field' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Value' })).toBeInTheDocument()
    // is_authored is not a column: the backend already rules a flip of it out of
    // change detection. It shows only where a scan, not a person, wrote the row.
    expect(within(table).queryByRole('columnheader', { name: /authored/i })).not.toBeInTheDocument()
    expect(within(table).getByText('from scan')).toBeInTheDocument()
    expect(screen.queryByText(/field_name: action/)).not.toBeInTheDocument()

    // The JSON payload is the value that blew the line out; it collapses to a
    // preview with the pretty-printed form one click away.
    const payload = within(table).getByRole('button', { name: /from_profile/ })
    expect(payload).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(payload)
    expect(payload).toHaveAttribute('aria-expanded', 'true')
    const pretty = payload.parentElement?.querySelector('pre')
    expect(pretty?.textContent).toContain('"mode": "${property.mode}"')
    expect(pretty?.textContent).toContain('\n')
  })

  it('offers Edit on the collapsed row, straight to the editor on this branch', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'added',
          name: 'checkout_started',
          parent: 'track',
          entity_id: 'ev-9',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'checkout_started', status: 'active' },
        },
        {
          entity_type: 'variable',
          kind: 'added',
          name: 'variant',
          parent: null,
          entity_id: 'var-3',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'variant' },
        },
        {
          entity_type: 'field_definition',
          kind: 'added',
          name: 'order_id',
          parent: 'track',
          entity_id: 'fd-2',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'order_id' },
        },
      ],
    })

    renderTab('feat-1')

    // No expansion first: the shortcut is the point.
    const edit = await screen.findByRole('link', { name: 'Edit checkout_started' })
    expect(edit).toHaveAttribute('href', '/p/demo/events/all/ev-9/edit?branch=feat-1')

    // A variable's Edit opens its own page, Definition tab first.
    // Before this it had no Edit at all and a reviewer had to
    // expand the row and find the small link after Revert.
    const editVariable = await screen.findByRole('link', { name: 'Edit variant' })
    expect(editVariable).toHaveAttribute(
      'href',
      '/p/demo/variables/var-3?branch=feat-1',
    )

    // Field definitions still have no editor to point at, so the row must not
    // grow a link that goes nowhere.
    expect(screen.queryByRole('link', { name: 'Edit order_id' })).not.toBeInTheDocument()
  })

  it('edits the branch-side copy of a renamed event, not the base-side id the row carries', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 1, changed: 0 },
      renames: [
        {
          entity_type: 'event',
          parent: 'track',
          removed_name: 'checkout_start',
          added_name: 'checkout_started',
        },
      ],
      entries: [
        {
          entity_type: 'event',
          kind: 'removed',
          name: 'checkout_start',
          parent: 'track',
          entity_id: 'ev-base',
          changes: [],
          field_changes: [],
          before: { name: 'checkout_start' },
          after: null,
        },
        {
          entity_type: 'event',
          kind: 'added',
          name: 'checkout_started',
          parent: 'track',
          entity_id: 'ev-branch',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'checkout_started' },
        },
      ],
    })

    renderTab('feat-1')

    const edit = await screen.findByRole('link', { name: 'Edit checkout_started' })
    expect(edit).toHaveAttribute('href', '/p/demo/events/all/ev-branch/edit?branch=feat-1')
  })

  it('does not offer Edit on a merged branch, whose writes nothing would refuse', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, MERGED], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.listImplementationTickets).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'added',
          name: 'checkout_started',
          parent: 'track',
          entity_id: 'ev-9',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'checkout_started' },
        },
      ],
    })

    renderTab('feat-merged')

    await screen.findByRole('button', { name: /checkout_started/i, expanded: false })
    expect(screen.queryByRole('link', { name: /^Edit / })).not.toBeInTheDocument()
  })

  it('links a diff row to the entity it describes, in the branch', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 1, removed: 0, changed: 0 },
      entries: [
        {
          entity_type: 'event',
          kind: 'added',
          name: 'checkout_started',
          parent: 'track',
          entity_id: 'ev-9',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'checkout_started', status: 'active' },
        },
      ],
    })

    renderTab('feat-1')

    fireEvent.click(await screen.findByRole('button', { name: /checkout_started/i, expanded: false }))

    const link = await screen.findByRole('link', { name: /Open event/i })
    // The event lives on the branch, so the link opens it there.
    expect(link).toHaveAttribute('href', '/p/demo/events/all/ev-9?branch=feat-1')
  })

  it('expands a change row to reveal the field diff and full state', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    vi.mocked(planBranchesApi.getConflicts).mockResolvedValue({ entities: [], unresolved_count: 0 })
    vi.mocked(planBranchesApi.listComments).mockResolvedValue([])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: false,
      summary: { added: 0, removed: 0, changed: 1 },
      entries: [
        {
          entity_type: 'variable',
          kind: 'changed',
          name: 'user_plan',
          parent: null,
          changes: ["variable_type: 'string' → 'enum'"],
          field_changes: [{ field: 'variable_type', before: 'string', after: 'enum' }],
          before: { name: 'user_plan', variable_type: 'string' },
          after: { name: 'user_plan', variable_type: 'enum' },
        },
      ],
    })

    renderTab()

    fireEvent.click(await screen.findByText('checkout-v2'))

    // The row is a collapsed, clickable disclosure until the user opens it.
    const row = await screen.findByRole('button', { name: /user_plan/i })
    expect(row).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Full state')).not.toBeInTheDocument()

    fireEvent.click(row)

    expect(row).toHaveAttribute('aria-expanded', 'true')
    // The field-level diff surfaces once expanded; for a modification the full
    // state is one more click, so it no longer dominates the row.
    expect(await screen.findByText('Field changes')).toBeInTheDocument()
    expect(screen.queryByText('Full state')).not.toBeInTheDocument()
    const fullToggle = screen.getByRole('button', { name: 'Show full property (2 properties)' })
    expect(fullToggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(fullToggle)
    expect(screen.getByText('Full state')).toBeInTheDocument()
    // The same toggle closes it again.
    expect(fullToggle).toHaveAttribute('aria-expanded', 'true')
    expect(fullToggle).toHaveAccessibleName('Hide full property (2 properties)')
    // Keys read as labels, with the raw key kept in the title.
    expect(screen.getByText('Property type')).toHaveAttribute('title', 'variable_type')
    // The before value of the changed field renders (the 'string' → 'enum' move).
    expect(screen.getByText('string')).toBeInTheDocument()
    expect(screen.getAllByText('variable_type').length).toBeGreaterThan(0)
    // The collapsed summary names the field in words, not its key.
    expect(screen.getByText('Property type string → enum')).toBeInTheDocument()

    fireEvent.click(fullToggle)
    expect(fullToggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Full state')).not.toBeInTheDocument()

    // Clicking again collapses the detail.
    fireEvent.click(row)
    expect(row).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Full state')).not.toBeInTheDocument()
  })

})

describe('BranchesTab housekeeping rows', () => {
  it('folds machine removals into one uncounted line, opened on request', async () => {
    mockBranchDetailQueries([MAIN, FEATURE])
    vi.mocked(planBranchesApi.diff).mockResolvedValue({
      behind_base: true,
      summary: { added: 1, removed: 0, changed: 0, housekeeping: 3 },
      entries: [
        {
          entity_type: 'event',
          kind: 'added',
          name: 'weather_alert:show:widget',
          parent: 'se',
          changes: [],
          field_changes: [],
          before: null,
          after: { name: 'weather_alert:show:widget' },
        },
        ...['property.adana', 'property.79602'].map((name) => ({
          entity_type: 'variable' as const,
          kind: 'removed' as const,
          name,
          parent: null,
          changes: [],
          field_changes: [],
          before: { name, description: 'Auto-detected property from data source scan' },
          after: null,
          housekeeping: 'unused scan variable retired',
        })),
        {
          entity_type: 'variable',
          kind: 'removed',
          name: 'property.city',
          parent: null,
          changes: [],
          field_changes: [],
          before: { name: 'property.city' },
          after: null,
          housekeeping: 'already removed on main',
        },
      ],
    })

    renderTab('feat-1')

    expect(await screen.findByText('weather_alert:show:widget')).toBeInTheDocument()
    // The reviewer's counts: one addition, no removals.
    expect(screen.getByText('+1')).toBeInTheDocument()
    expect(screen.queryByText('−3')).not.toBeInTheDocument()
    expect(screen.getByText('1 change')).toBeInTheDocument()

    const fold = screen.getByRole('button', {
      name: /2 unused scan properties retired · 1 removal already made on main/,
    })
    expect(fold).toHaveAttribute('aria-expanded', 'false')
    // No idref to a list that is not rendered.
    expect(fold).not.toHaveAttribute('aria-controls')
    expect(screen.queryByText('property.adana')).not.toBeInTheDocument()

    fireEvent.click(fold)
    expect(fold).toHaveAttribute('aria-controls')
    expect(screen.getByText('property.adana')).toBeInTheDocument()
    expect(screen.getByText('property.city')).toBeInTheDocument()
    expect(screen.getAllByText(/unused scan property retired/)).toHaveLength(2)

    // Nor does the merge confirmation list them: the dialog protects documented
    // values, overrides and drift history, none of which these rows have.
    vi.mocked(planBranchesApi.merge).mockResolvedValue({} as never)
    await clickMerge()
    await confirmMerge()
    await waitFor(() => expect(planBranchesApi.merge).toHaveBeenCalledWith('demo', 'feat-1'))
    expect(screen.queryByText('Merge deletes properties from main')).not.toBeInTheDocument()
  })
})

describe('BranchesTab ticket link', () => {
  const PROJ = makeBranch({ id: 'feat-proj', name: 'PROJ-4770', kind: 'working', status: 'draft' })

  it('links a branch named after a ticket through the meta field that links to it', async () => {
    mockBranchDetailQueries([MAIN, PROJ])
    vi.mocked(metaFieldsApi.list).mockResolvedValue([
      {
        id: 'mf-jira',
        project_id: 'p-1',
        name: 'jira',
        display_name: 'Jira',
        field_type: 'string',
        is_required: false,
        enum_options: null,
        default_value: null,
        link_template: 'https://jira.example/browse/${value}',
        order: 0,
        sensitivity: 'none',
      },
    ])

    renderTab('feat-proj')

    const link = await screen.findByRole('link', { name: /PROJ-4770/ })
    expect(link).toHaveAttribute('href', 'https://jira.example/browse/PROJ-4770')
    expect(link).toHaveAttribute('target', '_blank')
  })

  it('shows nothing when no meta field can link a key', async () => {
    mockBranchDetailQueries([MAIN, PROJ])
    renderTab('feat-proj')

    await waitFor(() => expect(planBranchesApi.diff).toHaveBeenCalledWith('demo', 'feat-proj'))
    await waitFor(() => expect(metaFieldsApi.list).toHaveBeenCalledWith('demo'))
    expect(screen.queryByRole('link', { name: /PROJ-4770/ })).not.toBeInTheDocument()
  })
})

describe('BranchesTab accessibility', () => {
  it('has no axe violations on the branch list and an open branch', async () => {
    vi.mocked(planBranchesApi.list).mockResolvedValue({ items: [MAIN, FEATURE], total: 2 })
    renderTab('feat-1')
    await screen.findAllByText('checkout-v2')
    await expectNoAxeViolations(document.body)
  })
})

