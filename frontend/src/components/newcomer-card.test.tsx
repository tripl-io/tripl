import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { toast } from 'sonner'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthContext, type AuthContextValue } from './auth-context'
import { CommandPaletteContext } from './command-palette-context'
import { NewcomerCard, type NewcomerRole } from './newcomer-card'
import { newcomerDismissalKey } from '@/lib/newcomerDismissal'
import { recordUnhandledFetch } from '@/test/fetchGuard'

vi.mock('sonner', () => ({ toast: vi.fn() }))

function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

const ROSTER = [
  { id: 'u-owner', email: 'ana@example.com', name: 'Ana Owner', role: 'owner', created_at: '2026-01-01T00:00:00Z' },
  { id: 'u-member', email: 'reader@example.com', name: 'Reader', role: 'member', created_at: '2026-01-02T00:00:00Z' },
  // No display name: shown by the part of the address before the @.
  { id: 'u-admin', email: 'adam.admin@example.com', name: null, role: 'admin', created_at: '2026-01-03T00:00:00Z' },
]

const MEMBERS = [
  { user_id: 'u-editor', name: 'Ed Editor', email: 'ed@example.com', role: 'editor', added_at: '2026-01-04T00:00:00Z' },
  { user_id: 'u-member', name: 'Reader', email: 'reader@example.com', role: 'viewer', added_at: '2026-01-05T00:00:00Z' },
]

function docSummary(path: string, title: string) {
  return {
    scope: 'project',
    path,
    title,
    description: '',
    tags: [],
    audience: 'both',
    revision: 1,
    size_bytes: 10,
    updated_at: '2026-01-01T00:00:00Z',
    updated_by_name: null,
    visibility: 'project',
    my_permission: 'read',
    shared: false,
  }
}

function mockFetch(opts: { docs?: unknown[]; docsFail?: boolean } = {}) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const url = String(input)
    if (url.includes('/users')) return jsonResponse(ROSTER)
    if (url.includes('/projects/shop/members')) return jsonResponse(MEMBERS)
    if (url.includes('/projects/shop/docs')) {
      if (opts.docsFail) return new Response('{}', { status: 404 })
      return jsonResponse({
        project: { slug: 'shop', name: 'Shop' },
        organization: { id: 'o1', slug: 'acme', name: 'Acme' },
        project_docs: opts.docs ?? [],
        organization_docs: [],
        limits: { max_file_bytes: 1, max_files: 1 },
      })
    }
    throw recordUnhandledFetch(url)
  })
}

function auth(userId = 'u-member'): AuthContextValue {
  return {
    user: {
      id: userId,
      email: 'reader@example.com',
      name: 'Reader',
      role: 'member',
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

function renderCard({
  role = 'viewer',
  userId,
  setOpen = vi.fn(),
}: { role?: NewcomerRole; userId?: string; setOpen?: (next: boolean) => void } = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={auth(userId)}>
        <CommandPaletteContext.Provider value={{ open: false, setOpen }}>
          <MemoryRouter>
            <NewcomerCard slug="shop" projectId="project-1" projectName="Shop" role={role} />
          </MemoryRouter>
        </CommandPaletteContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return { ...view, setOpen }
}

afterEach(() => {
  localStorage.clear()
  vi.restoreAllMocks()
  vi.mocked(toast).mockClear()
})

describe('NewcomerCard', () => {
  it('tells a viewer their role and names who owns and edits the project', async () => {
    mockFetch()
    renderCard({ role: 'viewer' })

    expect(screen.getByRole('heading', { name: 'You are a viewer in Shop' })).toBeInTheDocument()
    expect(screen.getByText(/Changes are made by its owners and editors/)).toBeInTheDocument()
    const contacts = await screen.findByTestId('newcomer-contacts')
    // Owners first, then admins; an admin with no name by the address's local part.
    expect(contacts).toHaveTextContent('Owners: Ana Owner and adam.admin. Editors: Ed Editor.')
    // Names only: a welcome card never prints a colleague's address.
    expect(contacts).not.toHaveTextContent('@')
  })

  it('names the owners, not the editors, to an editor', async () => {
    mockFetch()
    renderCard({ role: 'editor' })

    expect(screen.getByRole('heading', { name: 'You are an editor in Shop' })).toBeInTheDocument()
    // Creating or changing a scan takes an org owner or admin (scans.py
    // OwnerUserDep); an editor may only run one.
    expect(screen.getByText(/run scans here\. Data sources, scan setup/)).toBeInTheDocument()
    const contacts = await screen.findByTestId('newcomer-contacts')
    expect(contacts).toHaveTextContent('Owners: Ana Owner and adam.admin.')
    expect(contacts).not.toHaveTextContent('Editors')
  })

  it('offers the three first steps, and says Watch is on an event, not on the list', async () => {
    mockFetch()
    const { setOpen } = renderCard()

    fireEvent.click(screen.getByRole('button', { name: 'Find an event' }))
    expect(setOpen).toHaveBeenCalledWith(true)
    // Every status, not the Open-only default: a quiet project's history is
    // what the reader came for.
    expect(screen.getByRole('link', { name: 'Open the incidents' })).toHaveAttribute(
      'href',
      '/p/shop/alerting?status=all',
    )
    expect(screen.getByRole('link', { name: 'Watch the events you work with' })).toHaveAttribute(
      'href',
      '/p/shop/events',
    )
    expect(
      screen.getByText(/Open an event and press Watch: .* to you alone, not only to the project's alert destinations/),
    ).toBeInTheDocument()
    await screen.findByTestId('newcomer-contacts')
  })

  it("links the project's Start here note when the reader can open one", async () => {
    mockFetch({ docs: [docSummary('guides/setup.md', 'Setup'), docSummary('start-here.md', 'Start here')] })
    renderCard()

    expect(await screen.findByRole('link', { name: /Read the project's note: Start here/ })).toHaveAttribute(
      'href',
      '/p/shop/docs/project/start-here.md',
    )
  })

  it('shows no note link when there is none, or the docs cannot be read', async () => {
    const fetchSpy = mockFetch({ docsFail: true })
    renderCard()

    await screen.findByTestId('newcomer-contacts')
    await waitFor(() =>
      expect(fetchSpy.mock.calls.some(([input]) => String(input).includes('/projects/shop/docs'))).toBe(true),
    )
    expect(screen.queryByRole('link', { name: /Read the project's note/ })).toBeNull()
  })

  it('is dismissed per person, with Undo', async () => {
    mockFetch()
    const { unmount } = renderCard({ userId: 'u-member' })
    await screen.findByTestId('newcomer-contacts')

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss the welcome card' }))
    expect(screen.queryByRole('heading', { name: /You are a viewer/ })).toBeNull()
    expect(localStorage.getItem(newcomerDismissalKey('project-1', 'u-member'))).toBe('1')

    const options = vi.mocked(toast).mock.calls[0]?.[1] as { action: { label: string; onClick: () => void } }
    expect(options.action.label).toBe('Undo')
    act(() => options.action.onClick())
    expect(screen.getByRole('heading', { name: 'You are a viewer in Shop' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss the welcome card' }))
    unmount()
    // Someone else on the same browser still gets their own card.
    renderCard({ userId: 'u-other' })
    expect(screen.getByRole('heading', { name: 'You are a viewer in Shop' })).toBeInTheDocument()
    await screen.findByTestId('newcomer-contacts')
  })
})
