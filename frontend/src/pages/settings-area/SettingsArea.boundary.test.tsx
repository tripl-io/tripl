import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { authApi } from '@/api/auth'
import { projectsApi } from '@/api/projects'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import SettingsArea from './SettingsArea'

vi.mock('./ProfileSection', () => ({
  default: () => {
    throw new Error('section broke')
  },
}))

function ownerAuthValue(): AuthContextValue {
  return {
    user: {
      id: 'owner-1',
      email: 'owner@example.com',
      name: 'owner',
      role: 'owner',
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

function renderArea(section: string, search = '', auth: AuthContextValue = ownerAuthValue()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={auth}>
        {/* A DATA router: the layout's unsaved-work guard uses useBlocker,
            which has no context under a plain MemoryRouter. */}
        <RouterProvider
          router={createMemoryRouter([{ path: '*', element: <SettingsArea section={section} /> }], {
            initialEntries: [`/settings/${section}${search}`],
          })}
        />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SettingsArea with a section that throws', () => {
  it('keeps the settings rail and the back link', async () => {
    // The boundary reports what it caught; that report is expected here.
    const reported = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(authApi, 'status').mockResolvedValue({
      has_users: true,
      registration_enabled: false,
      public_demo: false,
    })
    vi.spyOn(projectsApi, 'list').mockResolvedValue([])

    renderArea('profile')

    expect(await screen.findByText('This page hit an error')).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: /settings/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /back/i })).toBeInTheDocument()
    expect(reported).toHaveBeenCalled()
  })
})
