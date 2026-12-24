import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { orgGroupsApi, type OrgGroup, type OrgGroupDetail } from '@/api/orgGroups'
import { orgsApi } from '@/api/orgs'
import { ActiveOrgContext } from '@/components/active-org-context'
import { UnsavedChangesProvider, type UnsavedWork } from '@/components/settings/unsaved-changes'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { authAs } from '@/test/auth'
import type { Role, UserListItem } from '@/types'
import OrgGroupsSection from './OrgGroupsSection'

/**
 * Organization › Groups (F20): any member reads the groups; owners and admins
 * create, rename, delete them (after a confirm) and pick members from the
 * organization's members.
 */

const STAMP = '2026-09-28T00:00:00Z'

function auth(role: Role): AuthContextValue {
  const value = authAs(role)
  return { ...value, user: value.user && { ...value.user, orgs: [] } }
}

function group(overrides: Partial<OrgGroup> & { id: string; name: string }): OrgGroup {
  return {
    description: '',
    member_count: 0,
    created_at: STAMP,
    updated_at: STAMP,
    managed_by_scim: false,
    ...overrides,
  }
}

function detail(base: OrgGroup, members: OrgGroupDetail['members'] = []): OrgGroupDetail {
  return { ...base, member_count: members.length, members }
}

function user(id: string, name: string): UserListItem {
  return { id, name, email: `${name.toLowerCase()}@example.com`, role: 'member', created_at: STAMP }
}

const ANALYSTS = group({ id: 'g1', name: 'Analysts', description: 'Data people', member_count: 1 })
const ALICE = { user_id: 'u-alice', name: 'Alice', email: 'alice@example.com', added_at: STAMP }

let unsaved: UnsavedWork | null = null
const SHELL = { registerUnsaved: (work: UnsavedWork | null) => { unsaved = work } }

function renderSection(role: Role = 'owner', groups: OrgGroup[] = [ANALYSTS]) {
  const list = vi.spyOn(orgGroupsApi, 'list').mockResolvedValue(groups)
  const get = vi.spyOn(orgGroupsApi, 'get').mockResolvedValue(detail(ANALYSTS, [ALICE]))
  const members = vi
    .spyOn(orgsApi, 'members')
    .mockResolvedValue([user('u-alice', 'Alice'), user('u-bob', 'Bob')])
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={auth(role)}>
        <ActiveOrgContext.Provider value={{ slug: 'acme', membership: null, orgs: [] }}>
          <MemoryRouter>
            <UnsavedChangesProvider value={SHELL}>
              <OrgGroupsSection />
            </UnsavedChangesProvider>
          </MemoryRouter>
        </ActiveOrgContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return { list, get, members }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Organization › Groups', () => {
  it("lists the active organization's groups", async () => {
    const { list } = renderSection()
    expect(await screen.findByText('Analysts')).toBeInTheDocument()
    expect(list).toHaveBeenCalledWith('acme')
    expect(screen.getByText('Data people')).toBeInTheDocument()
    expect(screen.getByText('1 member')).toBeInTheDocument()
  })

  it('creates a group', async () => {
    const created = group({ id: 'g2', name: 'Ops' })
    const create = vi.spyOn(orgGroupsApi, 'create').mockResolvedValue(detail(created))
    renderSection('admin')
    await screen.findByText('Analysts')

    // The form stays folded until asked for.
    expect(screen.queryByLabelText('Name')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'New group' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '  Ops ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create group' }))

    await waitFor(() => expect(create).toHaveBeenCalledWith('acme', { name: 'Ops', description: '' }))
    await waitFor(() => expect(screen.queryByLabelText('Name')).toBeNull())
  })

  it('folds the create form again on Cancel', async () => {
    renderSection('admin')
    await screen.findByText('Analysts')
    fireEvent.click(screen.getByRole('button', { name: 'New group' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByLabelText('Name')).toBeNull()
    expect(screen.getByRole('button', { name: 'New group' })).toBeInTheDocument()
  })

  it('renames a group, sending only what changed', async () => {
    const update = vi
      .spyOn(orgGroupsApi, 'update')
      .mockResolvedValue(detail({ ...ANALYSTS, name: 'Analytics' }, [ALICE]))
    renderSection()
    fireEvent.click(await screen.findByRole('button', { name: 'Manage Analysts' }))

    const input = await screen.findByDisplayValue('Analysts')
    fireEvent.change(input, { target: { value: 'Analytics' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(update).toHaveBeenCalledWith('acme', 'g1', { name: 'Analytics' }))
  })

  it('deletes a group only after the confirm', async () => {
    const remove = vi.spyOn(orgGroupsApi, 'delete').mockResolvedValue(undefined)
    renderSection()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete Analysts' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/Its members stay in the organization/)
    expect(remove).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete group' }))

    await waitFor(() => expect(remove).toHaveBeenCalledWith('acme', 'g1'))
  })

  it.each([
    ['with members', ANALYSTS],
    ['without members', { ...ANALYSTS, member_count: 0 }],
  ])('says before deleting a group %s that its Docs shares go with it', async (_what, target) => {
    renderSection('owner', [target])
    fireEvent.click(await screen.findByRole('button', { name: 'Delete Analysts' }))
    expect(await screen.findByRole('alertdialog')).toHaveTextContent(
      /Docs notes and folders shared with this group stop being shared with it, and creating the group again does not bring that back/,
    )
  })

  describe('with an unsaved edit', () => {
    const OPS = group({ id: 'g2', name: 'Ops' })

    async function editDescription() {
      const spies = renderSection('owner', [ANALYSTS, OPS])
      spies.get.mockImplementation(async (_org, id) => (id === 'g1' ? detail(ANALYSTS, [ALICE]) : detail(OPS)))
      fireEvent.click(await screen.findByRole('button', { name: 'Manage Analysts' }))
      fireEvent.change(await screen.findByDisplayValue('Data people'), { target: { value: 'Rewritten' } })
      return spies
    }

    it('registers it with the settings shell until it is undone', async () => {
      await editDescription()
      expect(unsaved?.keptBy('members')).toBe(false)
      expect(unsaved?.dirtyPaths).toEqual(['organization/groups'])

      fireEvent.change(screen.getByDisplayValue('Rewritten'), { target: { value: 'Data people' } })
      expect(unsaved).toBeNull()
    })

    it.each(['Manage Ops', 'Manage Analysts'])('asks before %s drops it', async (button) => {
      await editDescription()
      fireEvent.click(screen.getByRole('button', { name: button }))
      fireEvent.click(await screen.findByRole('button', { name: 'Keep editing' }))
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      expect(screen.getByDisplayValue('Rewritten')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: button }))
      fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
      await waitFor(() => expect(screen.queryByDisplayValue('Rewritten')).toBeNull())
      await waitFor(() => expect(unsaved).toBeNull())
    })

    it('stays open when another group is created', async () => {
      await editDescription()
      vi.spyOn(orgGroupsApi, 'create').mockResolvedValue(detail(group({ id: 'g3', name: 'New' })))
      fireEvent.click(screen.getByRole('button', { name: 'New group' }))
      fireEvent.change(screen.getByPlaceholderText('e.g. Analysts'), { target: { value: 'New' } })
      fireEvent.click(screen.getByRole('button', { name: 'Create group' }))
      await waitFor(() => expect(screen.queryByPlaceholderText('e.g. Analysts')).toBeNull())
      expect(screen.getByDisplayValue('Rewritten')).toBeInTheDocument()
    })

    it('keeps what was typed while its save was in flight', async () => {
      await editDescription()
      let answer: (group: OrgGroupDetail) => void = () => {}
      vi.spyOn(orgGroupsApi, 'update').mockImplementation(() => new Promise((resolve) => { answer = resolve }))
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
      await screen.findByRole('button', { name: 'Saving…' })
      fireEvent.change(screen.getByDisplayValue('Rewritten'), { target: { value: 'Rewritten twice' } })
      await act(async () => answer(detail({ ...ANALYSTS, description: 'Rewritten' }, [ALICE])))

      expect(screen.getByDisplayValue('Rewritten twice')).toBeInTheDocument()
      await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled())
    })
  })

  it('adds an organization member who is not in the group yet, and removes one', async () => {
    const add = vi.spyOn(orgGroupsApi, 'addMember').mockResolvedValue({
      user_id: 'u-bob',
      name: 'Bob',
      email: 'bob@example.com',
      added_at: STAMP,
    })
    const drop = vi.spyOn(orgGroupsApi, 'removeMember').mockResolvedValue(undefined)
    renderSection()
    fireEvent.click(await screen.findByRole('button', { name: 'Manage Analysts' }))
    expect(await screen.findByText('alice@example.com')).toBeInTheDocument()

    const picker = screen.getByLabelText('Organization member to add')
    await waitFor(() => expect(within(picker).getByRole('option', { name: /Bob/ })).toBeInTheDocument())
    // Alice is already in the group, so she is not offered.
    expect(within(picker).queryByRole('option', { name: /Alice/ })).toBeNull()
    fireEvent.change(picker, { target: { value: 'u-bob' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add to group' }))
    await waitFor(() => expect(add).toHaveBeenCalledWith('acme', 'g1', 'u-bob'))

    fireEvent.click(screen.getByRole('button', { name: 'Remove Alice from Analysts' }))
    await waitFor(() => expect(drop).toHaveBeenCalledWith('acme', 'g1', 'u-alice'))
  })

  it('shows a member the groups read-only', async () => {
    const { members } = renderSection('member')
    fireEvent.click(await screen.findByRole('button', { name: 'View Analysts' }))

    expect(await screen.findByText('alice@example.com')).toBeInTheDocument()
    expect(screen.getByText(/Owners and admins of the organization manage its groups/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create group' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete Analysts' })).toBeNull()
    expect(screen.queryByRole('button', { name: /Remove Alice/ })).toBeNull()
    expect(screen.queryByLabelText('Organization member to add')).toBeNull()
    expect(members).not.toHaveBeenCalled()
  })

  it('marks a SCIM-managed group and offers no manual rename or member edit', async () => {
    const managed = group({ id: 'g1', name: 'Analysts', member_count: 1, managed_by_scim: true })
    const { get, members } = renderSection('owner', [managed])
    get.mockResolvedValue(detail(managed, [ALICE]))

    expect(await screen.findByText('Managed by SCIM')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Manage Analysts' }))

    expect(await screen.findByText('alice@example.com')).toBeInTheDocument()
    expect(screen.getByText(/is managed by SCIM\. Change its name and members, or delete it, in your identity provider/)).toBeInTheDocument()
    expect(await screen.findByDisplayValue('Analysts')).toBeDisabled()
    expect(screen.queryByRole('button', { name: /Remove Alice/ })).toBeNull()
    expect(screen.queryByLabelText('Organization member to add')).toBeNull()
    expect(members).not.toHaveBeenCalled()
  })

  it('offers no Delete for a SCIM-managed group (the API refuses it with 409)', async () => {
    const managed = group({ id: 'g1', name: 'Analysts', managed_by_scim: true })
    renderSection('owner', [managed])
    expect(await screen.findByText('Managed by SCIM')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete Analysts' })).toBeNull()
  })

  it("keeps a SCIM-managed group's description editable", async () => {
    const managed = group({ id: 'g1', name: 'Analysts', description: 'Data people', managed_by_scim: true })
    const { get } = renderSection('owner', [managed])
    get.mockResolvedValue(detail(managed, [ALICE]))
    const update = vi
      .spyOn(orgGroupsApi, 'update')
      .mockResolvedValue(detail({ ...managed, description: 'Analytics team' }, [ALICE]))

    fireEvent.click(await screen.findByRole('button', { name: 'Manage Analysts' }))
    const description = await screen.findByDisplayValue('Data people')
    fireEvent.change(description, { target: { value: 'Analytics team' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(update).toHaveBeenCalledWith('acme', 'g1', { description: 'Analytics team' }))
  })

  // A new owner had no reason to make one: the page says what a group is for.
  it('says what a group is for, and where to use one when there are none', async () => {
    renderSection('owner', [])
    expect(
      await screen.findByText('No groups yet. Create one with New group, then choose it when you share a note in Docs.'),
    ).toBeInTheDocument()
    expect(screen.getByText(/Named sets of organization members, such as Analysts or On-call/)).toBeInTheDocument()
  })

  it('does not tell a member to create the group they cannot', async () => {
    renderSection('member', [])
    expect(await screen.findByText('No groups yet.')).toBeInTheDocument()
    expect(screen.queryByText(/New group/)).toBeNull()
  })
})
