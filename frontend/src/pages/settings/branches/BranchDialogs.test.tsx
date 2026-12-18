import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { branchSettingsApi } from '@/api/branchSettings'
import { extensionSettingsSection } from '@/extensions'
import { MergePolicyDialog } from './BranchDialogs'

vi.mock('@/api/branchSettings', () => ({
  branchSettingsApi: { get: vi.fn(), update: vi.fn() },
}))
const perms = vi.hoisted(() => ({ owner: true }))
vi.mock('@/lib/permissions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/permissions')>()),
  useIsOwner: () => perms.owner,
}))
vi.mock('@/extensions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/extensions')>()),
  extensionSettingsSection: vi.fn(),
}))

/**
 * The Merge policy dialog is the one place for a project's merge rules: the
 * two settings it holds, and a read-only list of the other gates that run on
 * every merge (the old Plan rules page).
 */
describe('MergePolicyDialog gates', () => {
  beforeEach(() => {
    perms.owner = true
    vi.mocked(extensionSettingsSection).mockReturnValue(undefined)
    vi.mocked(branchSettingsApi.get).mockResolvedValue({
      min_approvals: 1,
      block_self_approval: true,
    } as Awaited<ReturnType<typeof branchSettingsApi.get>>)
  })

  const renderDialog = () =>
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <MergePolicyDialog slug="demo" open onOpenChange={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    )

  it('lists the gates checked on every merge', async () => {
    renderDialog()
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('Also checked on every merge')).toBeInTheDocument()
    expect(within(dialog).getByText(/needs one of its owners’ approval/)).toBeInTheDocument()
    expect(within(dialog).getByText(/Required fields and contracts/)).toBeInTheDocument()
  })

  it('shows the Enterprise teaser with Compare editions in Community', async () => {
    renderDialog()
    expect(await screen.findByText('Organization rules are part of tripl Enterprise.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Compare editions/ })).toHaveAttribute(
      'href',
      'https://docs.tripl.io/editions',
    )
  })

  it('links Organization › Plan governance when the extension is installed', async () => {
    vi.mocked(extensionSettingsSection).mockReturnValue({
      item: { label: 'Plan governance' },
    } as unknown as ReturnType<typeof extensionSettingsSection>)
    renderDialog()
    const link = await screen.findByRole('link', { name: 'Organization › Plan governance' })
    expect(link).toHaveAttribute('href', '/settings/organization/governance')
    expect(screen.queryByText('Organization rules are part of tripl Enterprise.')).toBeNull()
  })

  it('names the governance section without a link for a non-owner', async () => {
    perms.owner = false
    vi.mocked(extensionSettingsSection).mockReturnValue({
      item: { label: 'Plan governance' },
    } as unknown as ReturnType<typeof extensionSettingsSection>)
    renderDialog()
    expect(await screen.findByText('Organization › Plan governance')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Organization › Plan governance' })).toBeNull()
  })
})
