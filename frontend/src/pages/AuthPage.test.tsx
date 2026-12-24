import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AuthPage from './AuthPage'
import { recordUnhandledFetch } from '@/test/fetchGuard'

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function urlOf(input: RequestInfo | URL) {
  return typeof input === 'string'
    ? input
    : input instanceof URL
      ? input.toString()
      : input.url
}

// Default the unauthenticated /auth/status probe to a provisioned instance with
// registration open, so the owner note stays hidden and the sign-up tab stays
// visible unless a test opts into another instance shape.
function mockStatus(hasUsers: boolean, registrationEnabled = true) {
  vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
    const url = urlOf(input)
    if (url.endsWith('/api/v1/auth/status')) {
      return Promise.resolve(
        jsonResponse({ has_users: hasUsers, registration_enabled: registrationEnabled }),
      )
    }
    return Promise.reject(new Error(`Unexpected request: ${url}`))
  })
}

// Broader router that also answers the password-reset endpoints. Re-implements
// the (already-installed) fetch spy so tests can opt into the reset flows.
function mockAuthFetch(options: { emailConfigured?: boolean } = {}) {
  const emailConfigured = options.emailConfigured ?? true
  vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
    const url = urlOf(input)
    if (url.endsWith('/api/v1/auth/status')) {
      return Promise.resolve(jsonResponse({ has_users: true, registration_enabled: true }))
    }
    if (url.endsWith('/api/v1/auth/password-reset/request')) {
      return Promise.resolve(
        jsonResponse({ message: 'neutral', email_configured: emailConfigured }),
      )
    }
    if (url.endsWith('/api/v1/auth/password-reset/confirm')) {
      return Promise.resolve(jsonResponse({ message: 'done' }))
    }
    return Promise.reject(new Error(`Unexpected request: ${url}`))
  })
}

const CHECKING_SIGN_IN_OPTIONS = 'Checking sign-in options…'

/**
 * Renders the page and, unless told not to, waits for the instance probe to
 * settle: the sign-in tabs and form only appear once it has answered.
 */
async function renderAuth(initialEntry = '/auth', { settle = true } = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const result = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <AuthPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  if (settle) {
    await waitFor(() => expect(screen.queryByText(CHECKING_SIGN_IN_OPTIONS)).not.toBeInTheDocument())
  }
  return result
}

describe('AuthPage', () => {
  beforeEach(() => {
    mockStatus(true)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('shows sign-in copy in the card header by default (login mode)', async () => {
    await renderAuth()

    expect(
      screen.getByRole('heading', { name: 'Sign in to tripl' }),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Use your account to access the workspace and monitoring tools.'),
    ).toBeInTheDocument()
  })

  it('updates the card title and subtitle to registration copy when the register tab is active', async () => {
    await renderAuth()

    // The register tab is the only "Create account" control while login mode is active.
    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    expect(
      screen.getByRole('heading', { name: 'Create your tripl account' }),
    ).toBeInTheDocument()
    expect(
      screen.getByText(
        'Set up your account to start tracking coverage, monitoring drift, and routing alerts.',
      ),
    ).toBeInTheDocument()
    // Login-only copy is gone once registration mode is active.
    expect(
      screen.queryByRole('heading', { name: 'Sign in to tripl' }),
    ).not.toBeInTheDocument()
  })

  it('restores the sign-in copy when switching back to the Sign in tab', async () => {
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    fireEvent.click(screen.getByRole('tab', { name: 'Sign in' }))

    expect(
      screen.getByRole('heading', { name: 'Sign in to tripl' }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: 'Create your tripl account' }),
    ).not.toBeInTheDocument()
  })

  it('gives the register tab and submit button distinct accessible names', async () => {
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    // Tab and submit no longer collide on the same accessible name.
    expect(screen.getByRole('tab', { name: 'Create account' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create your account' })).toBeInTheDocument()
  })

  it('advertises the unified password policy on the register form', async () => {
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    const password = screen.getByLabelText('Password') as HTMLInputElement
    expect(password.minLength).toBe(12)
    expect(
      screen.getByText('At least 12 characters, with a number and symbol.'),
    ).toBeInTheDocument()
  })

  it('exposes a forgot-password entry point in the login footer', async () => {
    await renderAuth()

    expect(
      screen.getByRole('button', { name: 'Forgot your password?' }),
    ).toBeInTheDocument()
    // The no-email way back in is not part of the default footer: it appears on
    // the reset form, and only on an instance that cannot send email.
    expect(screen.queryByText(/can't send email/)).not.toBeInTheDocument()
  })

  it('sends a reset request and shows a neutral confirmation when email is configured', async () => {
    mockAuthFetch({ emailConfigured: true })
    await renderAuth()

    fireEvent.click(screen.getByRole('button', { name: 'Forgot your password?' }))
    fireEvent.change(screen.getByLabelText('Email'), {
      target: { value: 'user@example.com' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send reset link' }))

    expect(
      await screen.findByText(/a password reset link is on its way/),
    ).toBeInTheDocument()
    // Neutral: it never states whether the account exists.
    expect(screen.queryByText(/no account/i)).not.toBeInTheDocument()
  })

  it('opens the reset-request form from ?mode=forgot, the session dialog link', async () => {
    mockAuthFetch({ emailConfigured: true })
    await renderAuth('/auth?mode=forgot')

    expect(screen.getByRole('button', { name: 'Send reset link' })).toBeInTheDocument()
  })

  it('says before the request when the instance cannot send email', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      if (String(input).endsWith('/api/v1/auth/status')) {
        return Promise.resolve(
          jsonResponse({ has_users: true, registration_enabled: true, email_configured: false }),
        )
      }
      return Promise.reject(recordUnhandledFetch(String(input)))
    })
    await renderAuth('/auth?mode=forgot')

    expect(
      await screen.findByText(/This instance can't send email, so no reset link will arrive/),
    ).toBeInTheDocument()
    // Still a form: the server's answer is the same neutral one either way.
    expect(screen.getByRole('button', { name: 'Send reset link' })).toBeEnabled()
  })

  // "Ask your instance owner to reset your password" named someone with no
  // way to do it. Both ways back in exist now, and the page names them.
  it('says who can hand over a reset link when the instance has no email configured', async () => {
    mockAuthFetch({ emailConfigured: false })
    await renderAuth()

    fireEvent.click(screen.getByRole('button', { name: 'Forgot your password?' }))
    fireEvent.change(screen.getByLabelText('Email'), {
      target: { value: 'user@example.com' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send reset link' }))

    expect(
      await screen.findByText(/An owner or admin of your organization can create one for you/),
    ).toHaveTextContent('Settings › Organization › Members')
    expect(screen.getByText('tripl-admin password-reset-link <your email>')).toBeInTheDocument()
    expect(screen.queryByText(/instance owner/)).not.toBeInTheDocument()
  })

  it('enters reset mode from an emailed ?reset_token link and confirms a new password', async () => {
    mockAuthFetch()
    await renderAuth('/auth?reset_token=tok-123')

    // The token in the URL switches the card straight into reset mode.
    expect(
      screen.getByRole('heading', { name: 'Choose a new password' }),
    ).toBeInTheDocument()

    const newPassword = screen.getByLabelText('New password') as HTMLInputElement
    expect(newPassword.minLength).toBe(12)

    fireEvent.change(newPassword, { target: { value: 'BrandNewPass9!' } })
    fireEvent.click(screen.getByRole('button', { name: 'Set new password' }))

    expect(
      await screen.findByText(/Your password has been reset/),
    ).toBeInTheDocument()
  })

  it('shows the first-account owner note only on a fresh instance in register mode', async () => {
    mockStatus(false)
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    expect(
      await screen.findByText(/The first account on a new instance becomes the owner/),
    ).toBeInTheDocument()

    // The note is register-only: it disappears back in login mode.
    fireEvent.click(screen.getByRole('tab', { name: 'Sign in' }))
    expect(
      screen.queryByText(/The first account on a new instance becomes the owner/),
    ).not.toBeInTheDocument()
  })

  it('hides the owner note on a provisioned instance', async () => {
    await renderAuth()

    // Let the /auth/status query settle (defaults to has_users: true).
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())
    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    expect(
      screen.queryByText(/The first account on a new instance becomes the owner/),
    ).not.toBeInTheDocument()
  })

  it('offers no sign-up form when the instance has registration closed', async () => {
    mockStatus(true, false)
    await renderAuth()

    // The policy is stated up front instead of being discovered from a 403 after
    // the visitor has filled in the form. It names who can reopen it, where
    // the rail puts the switch: Security & access is a Platform page, which an
    // owner who is not a platform admin cannot open.
    expect(
      await screen.findByText(
        'Sign-ups are closed on this instance. Ask your tripl administrator (a platform admin) to reopen sign-up under Settings → Platform → Security & access.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Settings → Instance/)).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Create account' })).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Create your account' }),
    ).not.toBeInTheDocument()
    // Signing in still works — only the sign-up half is withdrawn.
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('keeps the sign-up tab on an instance with registration open', async () => {
    await renderAuth()

    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())

    expect(
      await screen.findByRole('tab', { name: 'Create account' }),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Sign-ups are closed on this instance/)).not.toBeInTheDocument()
  })
  it('marks missing fields inline instead of a browser bubble, and sends nothing', async () => {
    await renderAuth()
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    const email = screen.getByLabelText('Email')
    const password = screen.getByLabelText('Password')
    expect(email).toHaveAttribute('aria-invalid', 'true')
    expect(email).toHaveAccessibleDescription('Required')
    expect(password).toHaveAttribute('aria-invalid', 'true')
    expect(email.closest('form')).toHaveAttribute('novalidate')
    // The refused submit never reached the API: only the status probe ran.
    expect(globalThis.fetch).toHaveBeenCalledTimes(1)
    // The first invalid control takes focus on the next frame.
    await waitFor(() => expect(email).toHaveFocus())
  })

  it('names the password rule under the field on a short register password', async () => {
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'short' } })
    const submit = screen.getByRole('button', { name: 'Create your account' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)

    const password = screen.getByLabelText('Password')
    expect(password).toHaveAttribute('aria-invalid', 'true')
    expect(
      await screen.findByText('Use at least 12 characters, with a number and a symbol.'),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).not.toHaveAttribute('aria-invalid')
  })

  // The form checked the length alone, so "correcthorsebattery" went out and
  // came back as "password: Value error, Password must be…".
  it('asks for the number and the symbol too, before sending anything', async () => {
    await renderAuth()
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'correcthorsebattery' },
    })
    const submit = screen.getByRole('button', { name: 'Create your account' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)

    expect(await screen.findByText('Add a number and a symbol.')).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toHaveAttribute('aria-invalid', 'true')
    // Only the status probe: the refused sign-up never reached the API.
    expect(globalThis.fetch).toHaveBeenCalledTimes(1)
  })

  it('says a server refusal under the field it names, without Pydantic’s prefix', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.endsWith('/api/v1/auth/status')) {
        return Promise.resolve(jsonResponse({ has_users: true, registration_enabled: true }))
      }
      if (url.endsWith('/api/v1/auth/register')) {
        return Promise.resolve(
          jsonResponse(
            {
              detail: [
                {
                  loc: ['body', 'password'],
                  msg: 'Value error, Password must be at least 12 characters and include a number and a symbol.',
                  type: 'value_error',
                },
              ],
            },
            422,
          ),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Password123!' } })
    const submit = screen.getByRole('button', { name: 'Create your account' })
    await waitFor(() => expect(submit).toBeEnabled())
    fireEvent.click(submit)

    const password = screen.getByLabelText('Password')
    await waitFor(() => expect(password).toHaveAttribute('aria-invalid', 'true'))
    expect(password).toHaveAccessibleDescription(
      'At least 12 characters, with a number and symbol. Password must be at least 12 characters and include a number and a symbol.',
    )
    expect(screen.queryByText(/Value error/)).not.toBeInTheDocument()
    expect(screen.queryByText(/^password:/)).not.toBeInTheDocument()
  })

  it('keeps a failed sign-in in the alert above the button', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.endsWith('/api/v1/auth/status')) {
        return Promise.resolve(jsonResponse({ has_users: true, registration_enabled: true }))
      }
      if (url.endsWith('/api/v1/auth/login')) {
        return Promise.resolve(jsonResponse({ detail: 'Invalid email or password' }, 401))
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    await renderAuth()

    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'who@example.com' } })
    // Any length: sign-in has no policy to check, and the server answers a
    // short wrong password the way it answers any wrong one.
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'short' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password')
    expect(screen.getByLabelText('Password')).not.toHaveAttribute('aria-invalid')
  })

  it('states the password rule once, as the hint, not again as the placeholder', async () => {
    await renderAuth()
    expect(screen.getByLabelText('Password')).toHaveAttribute('placeholder', 'Enter your password')

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    expect(screen.getByLabelText('Password')).toHaveAttribute('placeholder', 'Create a password')
    expect(document.title).toBe('Create account · tripl')
    fireEvent.click(screen.getByRole('tab', { name: 'Sign in' }))
    expect(document.title).toBe('Sign in · tripl')
    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    expect(screen.getByText('At least 12 characters, with a number and symbol.')).toBeInTheDocument()
  })

  it('tells a later sign-up they join as a member and see projects once given access', async () => {
    await renderAuth()
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    expect(
      await screen.findByText(
        'You join as a member: you can create projects of your own, and you see the team’s existing projects once an owner or admin adds you.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/receive access immediately/)).not.toBeInTheDocument()
    // The owner note is the first account's alone.
    expect(
      screen.queryByText(/The first account on a new instance becomes the owner/),
    ).not.toBeInTheDocument()
  })

  it('leaves the first account one note: that it becomes the owner', async () => {
    mockStatus(false)
    await renderAuth()

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

    expect(
      await screen.findByText(/The first account on a new instance becomes the owner/),
    ).toBeInTheDocument()
    expect(screen.queryByText(/You join as a member/)).not.toBeInTheDocument()
  })

  it('tells the product story the welcome screen tells, from the same pillars', async () => {
    await renderAuth()

    expect(
      screen.getByRole('heading', { level: 1, name: 'Your tracking plan, checked against your warehouse.' }),
    ).toBeInTheDocument()
    expect(screen.getByText('Tracking plan operations')).toBeInTheDocument()
    for (const title of ['Design what should be tracked', 'Watch the real data', 'Stay in control']) {
      expect(screen.getByText(title)).toBeInTheDocument()
    }
    // The lede is the same on either tab: it used to open "Sign in to…" above
    // the sign-up form too.
    expect(screen.queryByText(/^Sign in to manage/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Slack and Telegram/)).not.toBeInTheDocument()
  })

  it('shows the sign-in options loading, not the password form, while the probe is pending', async () => {
    let answerStatus: (response: Response) => void = () => {}
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.endsWith('/api/v1/auth/status')) {
        return new Promise<Response>((resolve) => {
          answerStatus = resolve
        })
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    await renderAuth('/auth', { settle: false })

    // On a public demo the form is useless, and it was what visitors saw.
    expect(screen.getByText(CHECKING_SIGN_IN_OPTIONS)).toBeInTheDocument()
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Create account' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Forgot your password?' })).not.toBeInTheDocument()

    answerStatus(jsonResponse({ has_users: true, registration_enabled: true }))
    expect(await screen.findByLabelText('Password')).toBeInTheDocument()
    expect(screen.queryByText(CHECKING_SIGN_IN_OPTIONS)).not.toBeInTheDocument()
  })

  it('shows the reset form from a reset link while the probe is still pending', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.endsWith('/api/v1/auth/status')) return new Promise<Response>(() => {})
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    await renderAuth('/auth?reset_token=tok-123', { settle: false })

    expect(screen.getByRole('heading', { name: 'Choose a new password' })).toBeInTheDocument()
    expect(screen.getByLabelText('New password')).toBeInTheDocument()
    expect(screen.queryByText(CHECKING_SIGN_IN_OPTIONS)).not.toBeInTheDocument()
  })

  describe('a refused or failing status probe', () => {
    afterEach(() => {
      vi.useRealTimers()
    })

    it('asks again after a 429 and then offers Google on a public demo', async () => {
      // The retries back off for seconds; fake timers skip them.
      vi.useFakeTimers({ shouldAdvanceTime: true })
      let calls = 0
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith('/api/v1/auth/status')) {
          calls += 1
          return Promise.resolve(
            calls === 1
              ? jsonResponse({ detail: 'Too many requests' }, 429)
              : jsonResponse({
                  has_users: true,
                  registration_enabled: false,
                  google_sign_in: true,
                  public_demo: true,
                }),
          )
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      await renderAuth('/auth', { settle: false })

      expect(screen.getByText(CHECKING_SIGN_IN_OPTIONS)).toBeInTheDocument()
      await act(() => vi.advanceTimersByTimeAsync(5_000))

      expect(await screen.findByRole('link', { name: 'Continue with Google' })).toBeInTheDocument()
      expect(calls).toBe(2)
      expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
      expect(screen.queryByText(/Couldn't load all sign-in options/)).not.toBeInTheDocument()
    })

    it('keeps the form, says so and lets the visitor retry once the probe has failed for good', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      let failing = true
      let calls = 0
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith('/api/v1/auth/status')) {
          calls += 1
          return Promise.resolve(
            failing
              ? jsonResponse({ detail: 'Too many requests' }, 429)
              : jsonResponse({ has_users: true, registration_enabled: true, google_sign_in: true }),
          )
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      await renderAuth('/auth', { settle: false })
      await act(() => vi.advanceTimersByTimeAsync(30_000))

      expect(await screen.findByText("Couldn't load all sign-in options.")).toBeInTheDocument()
      // The first try and three retries.
      expect(calls).toBe(4)
      // An operator can still sign in with a password: the server is the gate.
      expect(screen.getByLabelText('Password')).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: 'Continue with Google' })).not.toBeInTheDocument()

      failing = false
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

      expect(await screen.findByRole('link', { name: 'Continue with Google' })).toBeInTheDocument()
      expect(screen.queryByText(/Couldn't load all sign-in options/)).not.toBeInTheDocument()
    })

    it('does not ask again after another 4xx', async () => {
      let calls = 0
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith('/api/v1/auth/status')) {
          calls += 1
          return Promise.resolve(jsonResponse({ detail: 'Forbidden' }, 403))
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      await renderAuth()

      expect(await screen.findByText("Couldn't load all sign-in options.")).toBeInTheDocument()
      expect(calls).toBe(1)
    })
  })

  it('shows the product mark, a plain name placeholder and a password reveal', async () => {
    mockStatus(true)
    await renderAuth()

    expect(screen.getByText('tripl')).toBeInTheDocument()

    const password = screen.getByLabelText('Password')
    expect(password).toHaveAttribute('type', 'password')
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(password).toHaveAttribute('type', 'text')

    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    expect(screen.getByLabelText('Name')).toHaveAttribute('placeholder', 'Your name')
  })

  describe('hosted mode (F20)', () => {
    const HOSTED_STATUS = {
      has_users: true,
      registration_enabled: true,
      email_configured: true,
      deployment_mode: 'hosted',
      email_verification_required: true,
    }

    function mockHosted() {
      const bodies: unknown[] = []
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = urlOf(input)
        if (url.endsWith('/api/v1/auth/status')) return Promise.resolve(jsonResponse(HOSTED_STATUS))
        if (url.endsWith('/api/v1/auth/register')) {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          return Promise.resolve(
            jsonResponse(
              {
                id: 'user-9',
                email: 'founder@example.com',
                name: null,
                role: 'owner',
                is_platform_admin: false,
                email_verified: false,
                orgs: [{ slug: 'acme-labs', name: 'Acme Labs', role: 'owner' }],
                created_at: '2026-09-28T00:00:00Z',
                updated_at: '2026-09-28T00:00:00Z',
              },
              201,
            ),
          )
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      return bodies
    }

    it('asks for the organization and derives its slug from the name until edited', async () => {
      mockHosted()
      await renderAuth()
      fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

      const orgName = await screen.findByLabelText('Organization name')
      // The address is a preview until Edit is pressed.
      expect(screen.queryByLabelText('Organization URL slug')).toBeNull()
      fireEvent.change(orgName, { target: { value: 'Acme Labs' } })
      expect(screen.getByText('/o/acme-labs')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
      const orgSlug = screen.getByLabelText('Organization URL slug')
      expect(orgSlug).toHaveValue('acme-labs')
      fireEvent.change(orgSlug, { target: { value: 'acme' } })
      fireEvent.change(orgName, { target: { value: 'Acme Laboratories' } })
      expect(orgSlug).toHaveValue('acme')
      // No first-account note in hosted mode.
      expect(screen.queryByText(/The first account on a new instance/)).toBeNull()
    })

    it('refuses a malformed slug inline and sends nothing', async () => {
      const bodies = mockHosted()
      await renderAuth()
      fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

      fireEvent.change(await screen.findByLabelText('Organization name'), { target: { value: 'Acme' } })
      fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
      fireEvent.change(screen.getByLabelText('Organization URL slug'), { target: { value: 'Acme Labs' } })
      fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'founder@example.com' } })
      fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'a-long-enough-password-1' } })
      fireEvent.click(screen.getByRole('button', { name: 'Create your account' }))

      expect(screen.getByLabelText('Organization URL slug')).toHaveAttribute('aria-invalid', 'true')
      expect(bodies).toHaveLength(0)
    })

    it('sends the organization with the sign-up', async () => {
      const bodies = mockHosted()
      await renderAuth()
      fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))

      fireEvent.change(await screen.findByLabelText('Organization name'), { target: { value: 'Acme Labs' } })
      fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'founder@example.com' } })
      fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'a-long-enough-password-1' } })
      fireEvent.click(screen.getByRole('button', { name: 'Create your account' }))

      await waitFor(() => expect(bodies).toHaveLength(1))
      expect(bodies[0]).toEqual({
        email: 'founder@example.com',
        password: 'a-long-enough-password-1',
        org_name: 'Acme Labs',
        org_slug: 'acme-labs',
      })
    })
  })

  it('keeps the self-hosted sign-up form free of organization fields', async () => {
    await renderAuth()
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())
    fireEvent.click(screen.getByRole('tab', { name: 'Create account' }))
    expect(screen.queryByLabelText('Organization name')).toBeNull()
    expect(screen.queryByLabelText('Organization URL slug')).toBeNull()
  })
})

describe('AuthPage sign-in errors and extension panels', () => {
  beforeEach(() => {
    mockStatus(true)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('shows a failed single sign-on in its own words, never the provider text', async () => {
    await renderAuth('/auth?sso_error=email_not_verified')

    expect(screen.getByRole('alert')).toHaveTextContent(/did not confirm your email address/)
  })

  it.each([
    ['email_domain_not_allowed', /domain is not one this organization signs in with/],
    ['invalid_token', /could not be verified/],
    ['rate_limited', /Too many sign-in attempts/],
    ['membership_removed', /removed from this organization/],
    ['saml_signature_invalid', /not signed with a certificate this organization trusts/],
    ['saml_unsolicited', /started from your identity provider are not supported/],
    ['encrypted_assertion_unsupported', /turn assertion encryption off/],
  ])('words the backend code %s specifically', async (code, text) => {
    await renderAuth(`/auth?sso_error=${code}`)

    expect(screen.getByRole('alert')).toHaveTextContent(text)
  })

  it('offers no single sign-on button without an extension that provides one', async () => {
    await renderAuth()

    expect(screen.queryByRole('button', { name: 'Sign in with SSO' })).toBeNull()
  })

  describe('Sign in with Google', () => {
    function mockInstance(status: Record<string, unknown>) {
      vi.restoreAllMocks()
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith('/api/v1/auth/status')) {
          return Promise.resolve(
            jsonResponse({ has_users: true, registration_enabled: true, ...status }),
          )
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
    }

    it('offers Google when the instance has a client, keeping where to land', async () => {
      mockInstance({ google_sign_in: true })
      render(
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter initialEntries={[{ pathname: '/auth', state: { from: { pathname: '/projects' } } }]}>
            <AuthPage />
          </MemoryRouter>
        </QueryClientProvider>,
      )

      const link = await screen.findByRole('link', { name: 'Continue with Google' })
      expect(link.getAttribute('href')).toBe('/api/v1/auth/google/start?next=%2Fprojects')
      // The password form stays for accounts that have one.
      expect(screen.getByLabelText('Password')).toBeInTheDocument()
    })

    it('offers the instance OpenID Connect provider under its own label', async () => {
      mockInstance({ oidc_sign_in: true, oidc_button_label: 'Sign in with Okta' })
      render(
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter initialEntries={[{ pathname: '/auth', state: { from: { pathname: '/projects' } } }]}>
            <AuthPage />
          </MemoryRouter>
        </QueryClientProvider>,
      )

      const link = await screen.findByRole('link', { name: 'Sign in with Okta' })
      expect(link.getAttribute('href')).toBe('/api/v1/auth/oidc/start?next=%2Fprojects')
      expect(screen.queryByRole('link', { name: 'Continue with Google' })).not.toBeInTheDocument()
      expect(screen.getByLabelText('Password')).toBeInTheDocument()
    })

    it('shows no Google button without a client', async () => {
      mockInstance({ google_sign_in: false })
      await renderAuth()
      await screen.findByRole('tab', { name: 'Create account' })
      expect(screen.queryByRole('link', { name: 'Continue with Google' })).not.toBeInTheDocument()
    })

    it('a public demo takes no password sign-ups', async () => {
      mockInstance({ google_sign_in: true, public_demo: true })
      await renderAuth()
      await screen.findByRole('link', { name: 'Continue with Google' })
      expect(screen.queryByRole('tab', { name: 'Create account' })).not.toBeInTheDocument()
    })

    it('explains a closed sign-up', async () => {
      mockInstance({ google_sign_in: true })
      await renderAuth('/auth?sso_error=signup_closed')
      expect(
        await screen.findByText(/this instance is not taking new sign-ups/),
      ).toBeInTheDocument()
    })
  })
})
