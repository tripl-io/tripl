import { StrictMode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { RouterProvider, createMemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import App from '@/App'
import { TooltipProvider } from '@/components/ui/tooltip'
// Warmed here so the lazy route resolves from memory, not inside an assertion.
import '@/pages/settings-area/SettingsArea'
import '@/pages/ProjectsPage'

/**
 * The settings shell under the app's real route table. App renders the sections
 * through different wrappers, so some moves keep the shell mounted and others
 * mount a new one, which a test with a single catch-all route cannot show.
 */

const ME = {
  id: 'user-1',
  email: 'owner@example.com',
  name: 'Owner',
  role: 'owner',
  created_at: '2026-04-18T10:00:00Z',
  updated_at: '2026-04-18T10:00:00Z',
  is_platform_admin: true,
  orgs: [{ slug: 'default', name: 'Default', role: 'owner' }],
}

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

/** The session and an empty workspace; a section's own data is not the point here. */
function fetchMock(input: RequestInfo | URL) {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
  if (url.endsWith('/api/v1/auth/me')) return Promise.resolve(jsonResponse(ME))
  if (url.endsWith('/projects')) return Promise.resolve(jsonResponse([]))
  return Promise.resolve(jsonResponse({ detail: 'not mocked' }, 404))
}

function renderApp(path: string) {
  const router = createMemoryRouter([{ path: '*', element: <App /> }], { initialEntries: [path] })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // StrictMode as in main.tsx: it runs every effect twice on mount, which must
  // not read as a move.
  render(
    <StrictMode>
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>
    </StrictMode>,
  )
  return router
}

const rail = () => screen.findByRole('navigation', { name: 'Settings' })

async function follow(label: string) {
  const link = within(await rail()).getByRole('link', { name: label })
  link.focus()
  expect(link).toHaveFocus()
  fireEvent.click(link)
}

describe('SettingsLayout focus across the app routes', () => {
  beforeEach(() => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(fetchMock)
    // A desktop viewport: the rail is pinned, so its links can hold focus.
    const original = window.matchMedia
    window.matchMedia = ((query: string) => ({
      ...original(query),
      matches: query === '(min-width: 768px)',
    })) as typeof window.matchMedia
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it.each([
    ['organization/general', 'Members', 'members'],
    ['members', 'Details', 'organization/general'],
    ['organization/general', 'Profile', 'profile'],
    ['instance/storage', 'API keys', 'api-keys'],
    ['project/general', 'Details', 'organization/general'],
    ['organization/general', 'General', 'project/general'],
    ['profile', 'Storage', 'instance/storage'],
    ['platform/orgs/acme', 'Members', 'members'],
    ['organization/general', 'Storage', 'instance/storage'],
    ['members', 'Profile', 'profile'],
  ])('moves focus to the content from %s through the link %s', async (from, label, to) => {
    const router = renderApp(`/settings/${from}`)
    await follow(label)

    await waitFor(() => expect(router.state.location.pathname).toBe(`/settings/${to}`))
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
  })

  it('takes no focus on a page load, nor when settings are opened again from the app', async () => {
    const router = renderApp('/settings/organization/general')
    await rail()
    expect(document.body).toHaveFocus()

    await act(() => router.navigate('/workspace'))
    await waitFor(() => expect(screen.queryByRole('navigation', { name: 'Settings' })).toBeNull())
    await act(() => router.navigate('/settings/members'))
    await rail()
    expect(document.body).toHaveFocus()
  })
})
