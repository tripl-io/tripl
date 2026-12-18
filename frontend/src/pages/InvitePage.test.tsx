import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import InvitePage, { type InviteSignedInAccount } from './InvitePage'
import { AUTH_QUERY_KEY } from '@/components/auth-context'
import { authStatusKey } from '@/lib/queryKeys'
import { at } from '@/test/at'
import { INVITED_FACTS, WHAT_TRIPL_IS } from '@/lib/firstContact'


function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function urlOf(input: RequestInfo | URL) {
  return typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
}

const TOKEN = 'invite-token-abc'

function renderInvitePage(
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  signedIn?: InviteSignedInAccount,
) {
  // Answer the deployment-mode probe up front: the fetch stubs below refuse
  // anything they do not expect, and a refused probe is retried for seconds
  // before the password form shows.
  qc.setQueryData(authStatusKey(), { has_users: true })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/invite/${TOKEN}`]}>
        <Routes>
          <Route path="/invite/:token" element={<InvitePage signedIn={signedIn} />} />
          <Route path="/o/:org" element={<div>Joined organization home</div>} />
          <Route path="/o/:org/p/:slug/overview" element={<div>Project home</div>} />
          <Route path="/" element={<div>Signed in home</div>} />
          <Route path="/auth" element={<div>Sign in screen</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('InvitePage', () => {
  it('names the inviter and the organization and says what tripl is', async () => {
    // The invitee did not choose tripl: before any form they read who sent the
    // link, where to, what the tool does and that there is nothing to set up.
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({
            email: 'invitee@example.com',
            role: 'member',
            expires_at: '2026-08-01T00:00:00Z',
            inviter_name: 'Ann Lee',
            organization_name: 'Acme',
          }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Join Acme on tripl' }),
    ).toBeInTheDocument()
    expect(screen.getByText('Ann Lee')).toBeInTheDocument()
    expect(screen.getByText(/invited you to/).textContent).toBe('Ann Lee invited you to Acme as Member.')
    expect(
      screen.getByText(`${WHAT_TRIPL_IS} There is nothing for you to set up.`),
    ).toBeInTheDocument()
    // The three facts about the invitee themselves.
    for (const fact of INVITED_FACTS) {
      expect(screen.getByText(fact.title)).toBeInTheDocument()
      expect(screen.getByText(fact.body)).toBeInTheDocument()
    }
  })

  it('gives an invited admin only what tripl is, not the member facts', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({
            email: 'invitee@example.com',
            role: 'admin',
            expires_at: '2026-08-01T00:00:00Z',
            inviter_name: 'Ann Lee',
            organization_name: 'Acme',
          }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    expect(await screen.findByText(WHAT_TRIPL_IS)).toBeInTheDocument()
    expect(screen.queryByText(/nothing for you to set up/)).not.toBeInTheDocument()
    for (const fact of INVITED_FACTS) {
      expect(screen.queryByText(fact.title)).not.toBeInTheDocument()
    }
  })

  it('says "You were invited" when the inviter can no longer be named', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({
            email: 'invitee@example.com',
            role: 'member',
            expires_at: '2026-08-01T00:00:00Z',
            inviter_name: null,
            organization_name: 'Acme',
          }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    expect(
      await screen.findByText(
        (_content, element) =>
          element?.tagName === 'P' && element.textContent === 'You were invited to Acme as Member.',
      ),
    ).toBeInTheDocument()
  })

  it('shows who the invitation is for and the role it grants', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({
            email: 'invitee@example.com',
            role: 'member',
            expires_at: '2026-08-01T00:00:00Z',
          }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    expect(await screen.findByText('invitee@example.com')).toBeInTheDocument()
    // The invitation grants an organization role (F20 PR4: owner | admin |
    // member); what a member may do in each project lives on the project row.
    expect(screen.getByText('Member')).toBeInTheDocument()
    // The role is explained, not just named.
    expect(
      screen.getByText(
        'Member sees the projects they are added to, as an editor or a viewer of each.',
      ),
    ).toBeInTheDocument()
    // The address is fixed by the invitation, so there must be no way to
    // redirect it to a different identity.
    expect(screen.queryByLabelText(/email/i)).not.toBeInTheDocument()
  })

  it('surfaces the single neutral error for an unusable link without guessing why', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes('/auth/invitations/')) {
        return Promise.resolve(
          jsonResponse({ detail: 'This invitation link is invalid, expired, or already used.' }, 400),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    const note = await screen.findByText(/invalid, expired or already used/i)
    expect(note).toHaveTextContent('Ask whoever invited you to send a new one.')
    // The title stops inviting, and the way out is a real button.
    expect(
      screen.getByRole('heading', { level: 1, name: 'This invite link no longer works' }),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Go to sign in' }))
    expect(await screen.findByText('Sign in screen')).toBeInTheDocument()
    // No password form for a link that cannot be redeemed.
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
  })

  it('does not call a link dead when the check itself failed, and offers a retry', async () => {
    // A rate limit (or a 5xx, or no network) says nothing about the link. Telling
    // a valid invitee it "no longer works" sent them away from a good invite.
    let calls = 0
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        calls += 1
        if (calls === 1) {
          return Promise.resolve(jsonResponse({ detail: 'Too many requests.' }, 429))
        }
        return Promise.resolve(
          jsonResponse({
            email: 'invitee@example.com',
            role: 'member',
            expires_at: '2026-08-01T00:00:00Z',
          }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Could not check this invitation' }),
    ).toBeInTheDocument()
    expect(screen.queryByText('This invite link no longer works')).not.toBeInTheDocument()
    expect(screen.queryByText(/Ask whoever invited you to send a new one/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('invitee@example.com')).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { level: 1, name: 'Join this organization on tripl' }),
    ).toBeInTheDocument()
  })

  it('accepts the invitation and lands the new user in the app', async () => {
    const accepted = vi.fn()
    vi.spyOn(globalThis, 'fetch').mockImplementation(
      (input: RequestInfo | URL, init?: RequestInit) => {
        const url = urlOf(input)
        if (url.includes(`/auth/invitations/${TOKEN}/accept`)) {
          accepted(JSON.parse(String(init?.body)))
          return Promise.resolve(
            jsonResponse({ id: 'u1', email: 'invitee@example.com', role: 'member' }, 201),
          )
        }
        if (url.includes(`/auth/invitations/${TOKEN}`)) {
          return Promise.resolve(
            jsonResponse({
              email: 'invitee@example.com',
              role: 'member',
              expires_at: '2026-08-01T00:00:00Z',
            }),
          )
        }
        // No /auth/me: the accept response IS the session.
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      },
    )

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderInvitePage(qc)

    // The password policy is stated up front, not learned from a 422.
    const password = await screen.findByLabelText('Password')
    expect(password).toHaveAccessibleDescription('At least 12 characters, with a number and symbol.')
    expect(password).toHaveAttribute('autocomplete', 'new-password')

    fireEvent.change(password, {
      target: { value: 'Password123!' },
    })
    fireEvent.change(screen.getByLabelText(/Your name/i), { target: { value: 'New Person' } })
    fireEvent.click(screen.getByRole('button', { name: /accept invitation/i }))

    await waitFor(() => expect(accepted).toHaveBeenCalled())
    // Only a password and a display name are ever submitted — never an address
    // or a role, which the server takes from the invitation.
    expect(at(accepted.mock.calls, 0)[0]).toEqual({ password: 'Password123!', name: 'New Person' })
    expect(await screen.findByText('Signed in home')).toBeInTheDocument()
    expect(qc.getQueryData(['auth', 'me'])).toEqual({
      id: 'u1',
      email: 'invitee@example.com',
      role: 'member',
    })
  })
  it('marks a missing password under the field instead of a browser bubble', async () => {
    const accepted = vi.fn()
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}/accept`)) {
        accepted()
        return Promise.reject(new Error('should not submit'))
      }
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({ email: 'invitee@example.com', role: 'member', expires_at: '2026-08-01T00:00:00Z' }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    const password = await screen.findByLabelText('Password')
    // Accept stays pressable, so it can say what is missing.
    fireEvent.click(screen.getByRole('button', { name: /accept invitation/i }))

    expect(password).toHaveAttribute('aria-invalid', 'true')
    expect(password).toHaveAccessibleDescription(/Required/)
    await waitFor(() => expect(password).toHaveFocus())
    expect(accepted).not.toHaveBeenCalled()
  })

  // The form checked the length alone, so a long password with no number
  // went out and came back as "password: Value error, Password must be…".
  it('checks the number and the symbol as well as the length, before sending', async () => {
    const accepted = vi.fn()
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}/accept`)) {
        accepted()
        return Promise.reject(new Error('should not submit'))
      }
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({ email: 'invitee@example.com', role: 'member', expires_at: '2026-08-01T00:00:00Z' }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    renderInvitePage()

    const password = await screen.findByLabelText('Password')
    fireEvent.change(password, { target: { value: 'correcthorsebattery' } })
    fireEvent.click(screen.getByRole('button', { name: /accept invitation/i }))

    expect(password).toHaveAttribute('aria-invalid', 'true')
    expect(password).toHaveAccessibleDescription(/Add a number and a symbol\./)
    expect(accepted).not.toHaveBeenCalled()
  })

  it('says what the server refused under the field it names, in plain words', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}/accept`)) {
        return Promise.resolve(
          jsonResponse(
            {
              detail: [
                {
                  loc: ['body', 'name'],
                  msg: 'String should have at most 255 characters',
                  type: 'string_too_long',
                },
              ],
            },
            422,
          ),
        )
      }
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({ email: 'invitee@example.com', role: 'member', expires_at: '2026-08-01T00:00:00Z' }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    renderInvitePage()

    fireEvent.change(await screen.findByLabelText('Password'), { target: { value: 'Password123!' } })
    fireEvent.change(screen.getByLabelText(/Your name/i), { target: { value: 'N'.repeat(300) } })
    fireEvent.click(screen.getByRole('button', { name: /accept invitation/i }))

    const name = screen.getByLabelText(/Your name/i)
    await waitFor(() => expect(name).toHaveAttribute('aria-invalid', 'true'))
    expect(name).toHaveAccessibleDescription('String should have at most 255 characters')
    expect(screen.queryByText(/name: String/)).not.toBeInTheDocument()
  })

  it('lets the new user check the password they typed', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
      const url = urlOf(input)
      if (url.includes(`/auth/invitations/${TOKEN}`)) {
        return Promise.resolve(
          jsonResponse({ email: 'invitee@example.com', role: 'member', expires_at: '2026-08-01T00:00:00Z' }),
        )
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })

    renderInvitePage()

    const password = await screen.findByLabelText('Password')
    expect(password).toHaveAttribute('type', 'password')
    const toggle = screen.getByRole('button', { name: 'Show password' })
    fireEvent.click(toggle)
    expect(password).toHaveAttribute('type', 'text')
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
  })

  describe('signed in (F20)', () => {
    const PREVIEW = { email: 'member@example.com', role: 'member', expires_at: '2026-12-01T00:00:00Z' }
    const ME = {
      id: 'user-2',
      email: 'member@example.com',
      name: null,
      role: 'owner',
      is_platform_admin: false,
      email_verified: false,
      orgs: [{ slug: 'own-org', name: 'Own Org', role: 'owner' }],
      created_at: '2026-09-28T00:00:00Z',
      updated_at: '2026-09-28T00:00:00Z',
    }

    function signedInAs(email: string, signOut = vi.fn()): InviteSignedInAccount {
      return { email, isSigningOut: false, signOut }
    }

    it("shows the API's refusal for an unverified address in its own words", async () => {
      const bodies: unknown[] = []
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}/accept`)) {
          bodies.push(JSON.parse(String(init?.body ?? '{}')))
          return Promise.resolve(
            jsonResponse({ detail: 'Verify your email address before accepting an invitation.' }, 403),
          )
        }
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      renderInvitePage(undefined, signedInAs('member@example.com'))

      fireEvent.click(await screen.findByRole('button', { name: 'Accept with this account' }))

      expect(
        await screen.findByText('Verify your email address before accepting an invitation.'),
      ).toBeInTheDocument()
      // No password is asked for or sent: the account keeps its own.
      expect(screen.queryByLabelText('Password')).toBeNull()
      expect(bodies).toEqual([{}])
    })

    it('joins the signed-in account and opens the organization it joined', async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}/accept`)) {
          return Promise.resolve(
            jsonResponse({
              ...ME,
              email_verified: true,
              orgs: [...ME.orgs, { slug: 'acme', name: 'Acme', role: 'member' }],
            }),
          )
        }
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      qc.setQueryData(AUTH_QUERY_KEY, { ...ME, email_verified: true })
      renderInvitePage(qc, signedInAs('member@example.com'))

      fireEvent.click(await screen.findByRole('button', { name: 'Accept with this account' }))

      expect(await screen.findByText('Joined organization home')).toBeInTheDocument()
    })

    it('shows both the invited and the signed-in address', async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      renderInvitePage(undefined, signedInAs('other@example.com'))

      await screen.findByRole('button', { name: 'Accept with this account' })
      const note = screen.getByText(/This invite is for/)
      expect(note).toHaveTextContent('member@example.com')
      expect(note).toHaveTextContent('other@example.com')
    })

    it('offers to sign out and redeem the link into another account', async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      const signOut = vi.fn()
      renderInvitePage(undefined, signedInAs('someone@example.com', signOut))

      expect(await screen.findByText('someone@example.com')).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Sign out and use another account' }))
      expect(signOut).toHaveBeenCalledTimes(1)
    })

    it("opens the project's Home when the invitation named a project", async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}/accept`)) {
          return Promise.resolve(
            jsonResponse({
              ...ME,
              orgs: [...ME.orgs, { slug: 'acme', name: 'Acme', role: 'member' }],
              project_path: '/o/acme/p/checkout/overview',
            }),
          )
        }
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) {
          return Promise.resolve(jsonResponse({ ...PREVIEW, project_name: 'Checkout' }))
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      qc.setQueryData(AUTH_QUERY_KEY, ME)
      renderInvitePage(qc, signedInAs('member@example.com'))

      fireEvent.click(await screen.findByRole('button', { name: 'Accept with this account' }))

      expect(await screen.findByText('Project home')).toBeInTheDocument()
      // The session keeps the account only, not where it was sent.
      expect(qc.getQueryData<Record<string, unknown>>(AUTH_QUERY_KEY)).not.toHaveProperty('project_path')
    })
  })

  describe('into a project', () => {
    const PREVIEW = {
      email: 'invitee@example.com',
      role: 'member',
      expires_at: '2026-12-01T00:00:00Z',
      inviter_name: 'Ann Lee',
      organization_name: 'Acme',
      project_name: 'Checkout',
      note: 'Start with Home.\n<b>Ask me</b> about the missing events.',
    }

    it('names the project and shows the note as plain text from the inviter', async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      renderInvitePage()

      expect(
        (await screen.findByText(/You will start in the project/)).textContent,
      ).toBe('You will start in the project Checkout.')
      expect(screen.getByText('Note from Ann Lee')).toBeInTheDocument()
      const note = screen.getByTestId('invite-note')
      // Markup in the note stays text: nothing in it is rendered as HTML.
      expect(note.textContent).toBe(PREVIEW.note)
      expect(note.querySelector('b')).toBeNull()
    })

    it('shows neither line for an organization-only invitation', async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) {
          return Promise.resolve(jsonResponse({ ...PREVIEW, project_name: null, note: null }))
        }
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      renderInvitePage()

      expect(await screen.findByText(/invited you to/)).toBeInTheDocument()
      expect(screen.queryByText(/You will start in the project/)).toBeNull()
      expect(screen.queryByTestId('invite-note')).toBeNull()
    })

    it("lands the new account on the project's Home", async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}/accept`)) {
          return Promise.resolve(
            jsonResponse(
              { id: 'u1', email: 'invitee@example.com', role: 'member', project_path: '/o/acme/p/checkout/overview' },
              201,
            ),
          )
        }
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      renderInvitePage()

      fireEvent.change(await screen.findByLabelText('Password'), { target: { value: 'Password123!' } })
      fireEvent.click(screen.getByRole('button', { name: /accept invitation/i }))

      expect(await screen.findByText('Project home')).toBeInTheDocument()
    })

    it('ignores a project path that leaves the app', async () => {
      vi.spyOn(globalThis, 'fetch').mockImplementation((input: RequestInfo | URL) => {
        const url = urlOf(input)
        if (url.endsWith(`/auth/invitations/${TOKEN}/accept`)) {
          return Promise.resolve(
            jsonResponse({ id: 'u1', email: 'invitee@example.com', role: 'member', project_path: '//evil.example' }, 201),
          )
        }
        if (url.endsWith(`/auth/invitations/${TOKEN}`)) return Promise.resolve(jsonResponse(PREVIEW))
        return Promise.reject(new Error(`Unexpected request: ${url}`))
      })
      renderInvitePage()

      fireEvent.change(await screen.findByLabelText('Password'), { target: { value: 'Password123!' } })
      fireEvent.click(screen.getByRole('button', { name: /accept invitation/i }))

      expect(await screen.findByText('Signed in home')).toBeInTheDocument()
    })
  })
})
