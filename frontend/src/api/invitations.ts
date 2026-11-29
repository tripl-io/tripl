import { api } from './client'
import type { AuthUser, Role } from '../types'

/** A pending invitation as listed on Members. Never carries a redeemable token. */
export interface Invitation {
  id: string
  email: string
  role: Role
  invited_by_user_id: string | null
  expires_at: string
  created_at: string
  is_expired: boolean
  /** The project the invitee starts in, if the invitation names one. */
  project_id?: string | null
  /** Their role in that project; null without a project. */
  project_role?: InvitationProjectRole | null
  /** A plain-text note from the inviter. */
  note?: string | null
}

/** The project roles an invitation can grant: never manager or above. */
export type InvitationProjectRole = 'viewer' | 'editor'

/** The note's limit, as the API enforces it. */
export const INVITATION_NOTE_MAX_LENGTH = 500

/** What an owner or admin submits to invite one person. */
export interface InvitationCreateInput {
  email: string
  role: Role
  /** Start them in this project; omitted for an organization-only invitation. */
  project_id?: string | null
  project_role?: InvitationProjectRole | null
  note?: string | null
}

/** The account after accepting, plus the project's Home when the invitation named one. */
export type InvitationAccepted = AuthUser & {
  /** Org-qualified path of the project's Home, or null: the app picks the organization's home. */
  project_path?: string | null
}

/**
 * The mint response — the only place the redeem link ever appears.
 *
 * `accept_path` is a path rather than an absolute URL because the backend does
 * not reliably know its own public origin (proxy, or an SPA served elsewhere),
 * so the client joins it to `window.location.origin` instead of the server
 * guessing wrong and producing a link that does not work.
 */
export interface InvitationCreated {
  invitation: Invitation
  accept_path: string
  expires_at: string
}

/** What the redeem screen may show before the invitee has an account. */
export interface InvitationPreview {
  email: string
  role: Role
  expires_at: string
  /** Who sent it: their display name, else their address; null once their account is gone. */
  inviter_name?: string | null
  /** The organization it joins, as the invitation email names it. */
  organization_name?: string | null
  /** The project the invitee will start in, when the invitation names one. */
  project_name?: string | null
  /** The inviter's plain-text note, if any. */
  note?: string | null
}

export const invitationsApi = {
  list: () => api.get<Invitation[]>('/users/invitations'),
  create: (input: InvitationCreateInput) => api.post<InvitationCreated>('/users/invitations', input),
  revoke: (invitationId: string) => api.del(`/users/invitations/${invitationId}`),

  // Unauthenticated: the invitee has no account yet, which is the point.
  preview: (token: string) => api.get<InvitationPreview>(`/auth/invitations/${token}`),
  // Answers with the new account, already signed in (AuthUserResponse).
  accept: (token: string, password: string, name?: string) =>
    api.post<InvitationAccepted>(`/auth/invitations/${token}/accept`, { password, name: name || null }),
  // Signed in: joins THIS account to the invitation's organization (F20 PR6).
  // No password; 403 when the invitation names another address or, in hosted
  // mode, when this address is not verified yet; 409 when already a member.
  acceptSignedIn: (token: string) =>
    api.post<InvitationAccepted>(`/auth/invitations/${token}/accept`, {}),
}
