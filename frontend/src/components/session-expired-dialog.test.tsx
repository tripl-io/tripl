import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { authApi } from '@/api/auth'
import { ApiError } from '@/api/client'
import type { AuthUser } from '@/types'
import { SessionExpiredDialog } from './session-expired-dialog'

vi.mock('@/api/auth', () => ({ authApi: { status: vi.fn(), login: vi.fn() } }))
vi.mock('@/extensions', () => ({
  extensionAuthPanels: [{ id: 'sso', buttonLabel: 'Sign in with SSO' }],
}))

const statusMock = vi.mocked(authApi.status)
const OPEN_STATUS = { has_users: true, registration_enabled: true }

beforeEach(() => {
  statusMock.mockReset()
  statusMock.mockResolvedValue({ ...OPEN_STATUS })
})

function renderDialog() {
  const user = { id: 'u1', email: 'ada@example.com', name: 'Ada' } as AuthUser
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <SessionExpiredDialog user={user} onSignedIn={vi.fn()} onSignOut={vi.fn()} />
    </QueryClientProvider>,
  )
}

describe('SessionExpiredDialog', () => {
  it('offers password recovery in a new tab, keeping the draft on this page', async () => {
    renderDialog()
    const link = await screen.findByRole('link', { name: 'Forgot password?' })
    expect(link).toHaveAttribute('href', '/auth?mode=forgot')
    expect(link).toHaveAttribute('target', '_blank')
  })

  it('keeps Sign in as the primary action while it waits for a password', async () => {
    renderDialog()
    const signIn = await screen.findByRole('button', { name: 'Sign in' })
    expect(signIn).toBeDisabled()
    expect(signIn.className).toContain('disabled:bg-accent-solid')
  })

  it('shows no password form before the instance has said how to sign in', () => {
    statusMock.mockReturnValue(new Promise(() => {}))
    renderDialog()

    expect(screen.getByRole('status')).toHaveTextContent('Checking sign-in options…')
    expect(screen.queryByLabelText('Password')).toBeNull()
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
  })

  it('says ways in may be missing when the status is refused, and asks again', async () => {
    statusMock.mockRejectedValue(new ApiError('Forbidden', 403))
    renderDialog()

    const retry = await screen.findByRole('button', { name: 'Retry' })
    expect(screen.getByText("Couldn't load all sign-in options.")).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toBeInTheDocument()

    statusMock.mockResolvedValue({ ...OPEN_STATUS, google_sign_in: true })
    fireEvent.click(retry)
    expect(await screen.findByRole('link', { name: 'Continue with Google' })).toBeInTheDocument()
  })

  it('offers every way in the instance has, each in a new tab', async () => {
    statusMock.mockResolvedValue({
      ...OPEN_STATUS,
      google_sign_in: true,
      oidc_sign_in: true,
      oidc_button_label: 'Sign in with Okta',
    })
    renderDialog()

    await screen.findByRole('link', { name: 'Continue with Google' })
    const expected = {
      'Sign in with Okta': '/api/v1/auth/oidc/start',
      'Continue with Google': '/api/v1/auth/google/start',
      'Sign in with SSO': '/auth',
    }
    for (const [name, href] of Object.entries(expected)) {
      const link = screen.getByRole('link', { name })
      expect(link).toHaveAttribute('href', href)
      expect(link).toHaveAttribute('target', '_blank')
    }
    expect(screen.getByLabelText('Password')).toBeInTheDocument()
  })

  it('asks a public demo visitor for Google, not for a password they never had', async () => {
    statusMock.mockResolvedValue({ ...OPEN_STATUS, public_demo: true, google_sign_in: true })
    renderDialog()

    await screen.findByRole('link', { name: 'Continue with Google' })
    expect(screen.queryByLabelText('Password')).toBeNull()
    expect(screen.queryByRole('link', { name: 'Sign in with SSO' })).toBeNull()
    expect(screen.getByRole('link', { name: 'Sign in with a password' })).toHaveAttribute(
      'href',
      '/auth?mode=password',
    )
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
  })
})
