import { PageHeader } from '@/components/primitives/page-header'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams } from 'react-router-dom'

import { ApiError } from '@/api/client'
import { invitationsApi, type InvitationAccepted } from '@/api/invitations'
import { FieldError } from '@/components/forms/FieldError'
import { REQUIRED_MESSAGE, focusFirstInvalid, invalidAria } from '@/components/forms/validation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { TrifoldMark } from '@/components/states/brand-mark'
import { ROLE_OPTIONS, type AuthUser, type Role } from '@/types'
import { getErrorMessage } from '@/lib/utils'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { splitApiFieldErrors } from '@/lib/apiFieldErrors'
import {
  PASSWORD_MIN_LENGTH,
  PASSWORD_POLICY_HINT,
  passwordPolicyError,
} from '@/lib/passwordPolicy'
import { invitationPreviewKey } from '@/lib/queryKeys'
import { AUTH_QUERY_KEY } from '@/components/auth-context'
import { orgHomePath } from '@/lib/activeOrg'
import { PasswordInput } from '@/components/ui/password-input'
import { authStatusQueryOptions, isPublicDemoStatus } from '@/lib/deploymentMode'
import { INVITED_FACTS, NOTHING_TO_SET_UP, WHAT_TRIPL_IS, invitedToUse } from '@/lib/firstContact'

/**
 * What each ORGANIZATION role can do, in the words of the Concepts page's Roles
 * section (F20 PR4).
 */
const ROLE_BLURB: Readonly<Record<Role, string>> = {
  owner: 'has full control of the organization, including every project, data sources, members and other owners.',
  admin: 'administers the organization — every project, data sources, scans and members — except managing owners.',
  member: 'sees the projects they are added to, as an editor or a viewer of each.',
}

/**
 * Statuses that mean the link itself is spent. The API answers an unknown,
 * expired or used token with one neutral 400; 404 and 410 are read the same way
 * so a future route change cannot turn a dead link into a "try again".
 */
const DEAD_LINK_STATUSES: ReadonlySet<number> = new Set([400, 404, 410])

/** The accept request's fields this form has an input for. */
const INVITE_SERVER_FIELDS = ['password', 'name'] as const

function isDeadLinkError(error: unknown): boolean {
  return error instanceof ApiError && DEAD_LINK_STATUSES.has(error.status)
}

/** The signed-in account a visitor arrived with, for accepting into it. */
export interface InviteSignedInAccount {
  email: string
  isSigningOut: boolean
  signOut: () => void
}

/**
 * The organization an acceptance added: in the account's list now, not before.
 * `null` when it cannot tell, and the app's home picks one.
 */
function joinedOrgSlug(before: AuthUser | null | undefined, after: AuthUser): string | null {
  const known = new Set((before?.orgs ?? []).map((org) => org.slug))
  return after.orgs.find((org) => !known.has(org.slug))?.slug ?? null
}

/**
 * The project's Home the acceptance granted, when the invitation named one. Only
 * an in-app path is followed, so a malformed answer cannot send anyone off-site.
 */
function acceptedProjectPath(accepted: InvitationAccepted): string | null {
  const path = accepted.project_path
  return path && path.startsWith('/') && !path.startsWith('//') ? path : null
}

/** The account part of the answer, for the session cache. */
function accountOf(accepted: InvitationAccepted): AuthUser {
  const { project_path: _projectPath, ...user } = accepted
  return user
}

/**
 * Redeem an invitation into an account.
 *
 * Reachable without a session by design — the whole point is that this person
 * cannot sign in yet. The address and role come from the invitation, so this
 * form only ever asks for a password and a display name; there is no field that
 * could redirect the invite to a different identity.
 *
 * Unknown, expired and already-used links are indistinguishable here because
 * the API answers all three identically, and this screen must not undo that by
 * guessing at a friendlier explanation.
 *
 * `signedIn` (F20): the visitor arrived signed in. The invitation then joins
 * THAT account to the organization — no password — or they sign out to redeem
 * it into another one. What the API refuses (the invitation names another
 * address; hosted mode and this address is not verified yet) is shown in its
 * own words.
 */
export default function InvitePage({ signedIn }: { signedIn?: InviteSignedInAccount } = {}) {
  const authStatusQuery = useQuery(authStatusQueryOptions())
  const publicDemo = isPublicDemoStatus(authStatusQuery.data)
  const { token = '' } = useParams<{ token: string }>()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  // Problems are marked once Accept was pressed, not while typing.
  const [submitted, setSubmitted] = useState(false)

  const previewQuery = useQuery({
    meta: SILENT_ERROR_META,
    queryKey: invitationPreviewKey(token),
    queryFn: () => invitationsApi.preview(token),
    retry: false,
  })

  const joinMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => invitationsApi.acceptSignedIn(token),
    onSuccess: (accepted: InvitationAccepted) => {
      const user = accountOf(accepted)
      const joined = joinedOrgSlug(queryClient.getQueryData<AuthUser | null>(AUTH_QUERY_KEY), user)
      queryClient.setQueryData<AuthUser | null>(AUTH_QUERY_KEY, user)
      // The project the invitation named opens first; otherwise the organization.
      const projectPath = acceptedProjectPath(accepted)
      void navigate(projectPath ?? (joined ? orgHomePath(joined) : '/'), { replace: true })
    },
  })

  const acceptMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => invitationsApi.accept(token, password, name.trim() || undefined),
    onSuccess: (accepted: InvitationAccepted) => {
      // The API already set the session cookie and answered with the account.
      // Writing it straight into the session query is what lands the user in
      // the app: a refetch left the session "anonymous" until /auth/me came
      // back, long enough for the sign-in screen to flash.
      queryClient.setQueryData<AuthUser | null>(AUTH_QUERY_KEY, accountOf(accepted))
      void navigate(acceptedProjectPath(accepted) ?? '/', { replace: true })
    },
  })

  const preview = previewQuery.data
  // The whole policy, as sign-up checks it: the length alone let a password
  // without a number through to a 422.
  const passwordProblem = password ? passwordPolicyError(password) : REQUIRED_MESSAGE
  // What the server refused, beside the input it names.
  const acceptServer = splitApiFieldErrors(acceptMut.error, INVITE_SERVER_FIELDS)
  const passwordError = (submitted ? passwordProblem : null) ?? acceptServer.fields.password ?? null
  const nameError = acceptServer.fields.name ?? null

  const roleLabel = preview
    ? ROLE_OPTIONS.find((r) => r.value === preview.role)?.label ?? preview.role
    : null
  const roleBlurb = publicDemo
    ? 'receives viewer access to the demo projects of this organization, including ones generated later. Use a verified Google account matching the invited email address.'
    : preview ? ROLE_BLURB[preview.role] : undefined
  // Only the API's invalid-token answer means the link is dead. A network
  // failure, a 5xx or a rate limit says nothing about the link, and telling a
  // valid invitee to ask for a new one sent them away from a working invite.
  const linkIsDead = previewQuery.isError && isDeadLinkError(previewQuery.error)
  const checkFailed = previewQuery.isError && !linkIsDead
  const title = linkIsDead
    ? 'This invite link no longer works'
    : checkFailed
      ? 'Could not check this invitation'
      : preview?.organization_name
        ? `Join ${preview.organization_name} on tripl`
        : 'Join this organization on tripl'

  return (
    // The sign-in page's shell — accent wash, the product mark, one card — so
    // the first screen a teammate ever sees is recognisably tripl.
    <div
      className="min-h-screen text-fg"
      style={{
        background:
          'radial-gradient(circle at top left, var(--accent-soft), transparent 32%), var(--bg)',
      }}
    >
      <div className="mx-auto flex min-h-screen max-w-md flex-col gap-6 px-6 py-10 sm:pt-[12vh]">
        <div className="flex items-center gap-2">
          <TrifoldMark size={24} />
          {/* A logo, not UI text: drawn at the sidebar wordmark's fixed 18px. */}
          <span
            className="font-bold leading-none tracking-[-0.045em]"
            style={{ color: 'var(--fg)', fontSize: 18 }}
          >
            tripl
          </span>
        </div>
        <div
          className="space-y-4 rounded-card border p-6 shadow-lg border-border bg-bg-elevated"
        >
          <PageHeader title={title} />

          {/* Who sent this and what tripl is, before any form: the invitee
              did not choose the tool, and a link from an unnamed sender to an
              unknown product is the shape of phishing. The public demo's
              invitee only looks around, so the "channel" sentence is not theirs. */}
          {preview && !publicDemo && (
            <div className="space-y-1">
              <p className="text-body">
                {preview.inviter_name ? (
                  <>
                    <strong>{preview.inviter_name}</strong> invited you
                  </>
                ) : (
                  'You were invited'
                )}
                {preview.organization_name ? (
                  <>
                    {' '}to <strong>{preview.organization_name}</strong>.
                  </>
                ) : (
                  '.'
                )}
              </p>
              {preview.project_name && (
                <p className="text-body">
                  You will start in the project <strong>{preview.project_name}</strong>.
                </p>
              )}
              {/* The inviter's own words, as plain text: React escapes it, and
                  it is labelled so it cannot pass for tripl's text. */}
              {preview.note && (
                <figure className="m-0 rounded-card border border-border-subtle px-3 py-2">
                  <figcaption className="text-caption text-fg-tertiary">
                    {preview.inviter_name ? `Note from ${preview.inviter_name}` : 'Note from the inviter'}
                  </figcaption>
                  <blockquote className="m-0 whitespace-pre-line break-words text-body-sm" data-testid="invite-note">
                    {preview.note}
                  </blockquote>
                </figure>
              )}
              <p className="text-body-sm text-fg-tertiary">
                {invitedToUse(preview.role)
                  ? `${WHAT_TRIPL_IS} ${NOTHING_TO_SET_UP}`
                  : WHAT_TRIPL_IS}
              </p>
              {/* An admin or an owner is invited to run tripl: the member's
                  facts ("nothing to set up") are not theirs. */}
              {invitedToUse(preview.role) && (
                <dl className="space-y-1 pt-1 text-body-sm">
                  {INVITED_FACTS.map((fact) => (
                    <div key={fact.title}>
                      <dt className="font-medium">{fact.title}</dt>
                      <dd className="m-0 text-fg-tertiary">{fact.body}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </div>
          )}

          {previewQuery.isLoading && (
            <p className="text-body text-fg-tertiary">
              Checking your invitation…
            </p>
          )}

          {linkIsDead && (
            <div className="space-y-4">
              <div className="space-y-1">
                <p role="alert" className="text-body text-destructive">
                  {getErrorMessage(previewQuery.error)}
                </p>
                <p className="text-body-sm text-fg-tertiary">
                  Ask whoever invited you to send a new link.
                </p>
              </div>
              <Button
                type="button"
                variant="outline"
                size="lg"
                className="w-full justify-center"
                onClick={() => void navigate('/auth')}
              >
                Go to sign in
              </Button>
            </div>
          )}

          {checkFailed && (
            <div className="space-y-4">
              <div className="space-y-1">
                <p role="alert" className="text-body text-destructive">
                  {getErrorMessage(previewQuery.error)}
                </p>
                <p className="text-body-sm text-fg-tertiary">
                  Your link may still be fine. Try again in a moment.
                </p>
              </div>
              <Button
                type="button"
                size="lg"
                className="w-full justify-center"
                disabled={previewQuery.isFetching}
                onClick={() => void previewQuery.refetch()}
              >
                {previewQuery.isFetching ? 'Checking…' : 'Try again'}
              </Button>
            </div>
          )}

          {preview && signedIn && (
            <div className="space-y-4">
              <div className="space-y-1">
                <p className="text-body text-fg-tertiary">
                  You were invited as <strong>{preview.email}</strong>, joining as{' '}
                  <strong>{roleLabel}</strong>. You are signed in as{' '}
                  <strong>{signedIn.email}</strong>.
                </p>
                {roleBlurb && (
                  <p className="text-body-sm text-fg-tertiary">
                    {`${roleLabel} ${roleBlurb}`}
                  </p>
                )}
              </div>

              {joinMut.isError && (
                <p role="alert" className="text-body-sm text-destructive">
                  {getErrorMessage(joinMut.error)}
                </p>
              )}

              <Button
                type="button"
                size="lg"
                className="w-full justify-center"
                disabled={joinMut.isPending}
                onClick={() => joinMut.mutate()}
              >
                {joinMut.isPending ? 'Joining…' : 'Accept with this account'}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="lg"
                className="w-full justify-center"
                disabled={signedIn.isSigningOut}
                onClick={signedIn.signOut}
              >
                {signedIn.isSigningOut ? 'Signing out…' : 'Sign out and use another account'}
              </Button>
            </div>
          )}

          {preview && !signedIn && authStatusQuery.isPending && (
            <p className="text-body text-fg-tertiary">Checking sign-in options…</p>
          )}

          {preview && !signedIn && !authStatusQuery.isPending && publicDemo && (
            <div className="space-y-4">
              <p className="text-body text-fg-tertiary">
                You were invited as <strong>{preview.email}</strong>. Sign in with Google using
                this email address to accept the invitation and receive viewer access to the demo projects of this organization, including ones generated later.
              </p>
              <Button
                type="button"
                size="lg"
                className="w-full justify-center"
                onClick={() => void navigate('/auth', {
                  state: { from: { pathname: `/invite/${token}` } },
                })}
              >
                Sign in with Google
              </Button>
            </div>
          )}

          {preview && !signedIn && !authStatusQuery.isPending && !publicDemo && (
            <>
              <div className="space-y-1">
                <p className="text-body text-fg-tertiary">
                  You were invited as <strong>{preview.email}</strong>, joining as{' '}
                  <strong>{roleLabel}</strong>. Set a password to finish.
                </p>
                {/* What the role means, since "Editor" alone does not say
                    (website/docs/use/concepts.md, Roles). */}
                {roleBlurb && (
                  <p className="text-body-sm text-fg-tertiary">
                    {`${roleLabel} ${roleBlurb}`}
                  </p>
                )}
              </div>
              <form
                className="space-y-3"
                // Checked here and marked under the field, not by a browser
                // bubble; Accept stays pressable so it can say what is missing.
                noValidate
                onSubmit={(e) => {
                  e.preventDefault()
                  setSubmitted(true)
                  if (passwordProblem) {
                    const form = e.currentTarget
                    requestAnimationFrame(() => focusFirstInvalid(form))
                    return
                  }
                  acceptMut.mutate()
                }}
              >
                <div className="space-y-1.5">
                  <Label htmlFor="invite-name" optional>
                    Your name
                  </Label>
                  <Input
                    id="invite-name"
                    autoComplete="name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    {...invalidAria('invite-name', nameError)}
                  />
                  <FieldError inputId="invite-name" message={nameError} announce className="mt-0" />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="invite-password">Password</Label>
                  {/* The policy up front, as on sign-up, rather than learned from
                      a 422 after submitting. */}
                  <PasswordInput
                    id="invite-password"
                    autoComplete="new-password"
                    aria-required
                    minLength={PASSWORD_MIN_LENGTH}
                    aria-invalid={passwordError ? true : undefined}
                    aria-describedby={
                      passwordError ? 'invite-password-hint invite-password-error' : 'invite-password-hint'
                    }
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                  <p id="invite-password-hint" className="text-body-sm text-fg-tertiary">
                    {PASSWORD_POLICY_HINT}
                  </p>
                  <FieldError
                    inputId="invite-password"
                    message={passwordError}
                    announce={acceptMut.isError}
                    className="mt-0"
                  />
                </div>

                {acceptServer.message && (
                  <p role="alert" className="text-body-sm text-destructive">
                    {acceptServer.message}
                  </p>
                )}

                <Button type="submit" size="lg" className="w-full justify-center" disabled={acceptMut.isPending}>
                  {acceptMut.isPending ? 'Creating your account…' : 'Accept invitation'}
                </Button>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
