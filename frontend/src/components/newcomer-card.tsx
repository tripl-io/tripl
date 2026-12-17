import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { BellRing, BookOpen, Eye, Search, X } from 'lucide-react'
import { toast } from 'sonner'
import { docsApi } from '@/api/docs'
import { useAuth } from '@/components/auth-context'
import { useCommandPalette } from '@/components/command-palette-context'
import { Panel } from '@/components/settings/kit'
import { useProjectContacts } from '@/hooks/useProjectContacts'
import { docRoute } from '@/lib/docTree'
import { docsTreeKey } from '@/lib/docsQueryKeys'
import { currentOrgSlug, getAlertingPath, projectPath } from '@/lib/navigation'
import { setNewcomerDismissed, useNewcomerDismissed } from '@/lib/newcomerDismissal'
import { FALLBACK_OWNER_LABEL, joinNames } from '@/lib/projectContacts'
import { findStartHereNote } from '@/lib/startHereNote'
import { INBOX_ALL_STATUS_PARAM } from '@/pages/alerting/inboxFilters'

/** The project role the card speaks to: an owner gets the setup checklist instead. */
export type NewcomerRole = 'viewer' | 'editor'

interface NewcomerCardProps {
  slug: string
  projectId: string
  projectName: string
  role: NewcomerRole
}

const ROLE_SENTENCE: Record<NewcomerRole, string> = {
  viewer: 'You can open everything here. Changes are made by its owners and editors.',
  editor:
    'You can change the plan and alerting and run scans here. Data sources, scan setup and who belongs to the project are up to its owners.',
}

/**
 * The first screen of a project for someone who did not set it up: an editor
 * or a viewer, often arriving from an alert in Slack or Telegram. The setup
 * checklist is the owner's; this says who the reader is here, who to ask, and
 * the three things worth doing first.
 *
 * Dismissed per person and per project (lib/newcomerDismissal.ts), with Undo.
 */
export function NewcomerCard({ slug, projectId, projectName, role }: NewcomerCardProps) {
  const { user } = useAuth()
  const dismissed = useNewcomerDismissed(projectId, user?.id)
  const { setOpen: setPaletteOpen } = useCommandPalette()
  const contacts = useProjectContacts(slug, { enabled: !dismissed })
  // The tree lists only the notes this reader may open, so a Start here note
  // that is private or restricted to others is simply not found. A failed or
  // missing docs endpoint means no link, never an error on the Overview.
  const treeQuery = useQuery({
    queryKey: docsTreeKey(slug),
    queryFn: ({ signal }) => docsApi.tree(slug, signal),
    enabled: !dismissed,
    retry: false,
    staleTime: 5 * 60_000,
  })

  if (!user || dismissed) return null

  const startHere = findStartHereNote(treeQuery.data?.project_docs)
  const owners = contacts.isLoaded
    ? joinNames(contacts.owners) || FALLBACK_OWNER_LABEL
    : null
  const editors = role === 'viewer' ? joinNames(contacts.editors) : ''
  const userId = user.id

  function handleDismiss(): void {
    setNewcomerDismissed(projectId, userId, true)
    toast('Welcome card hidden', {
      id: `newcomer-dismissed:${projectId}`,
      action: { label: 'Undo', onClick: () => setNewcomerDismissed(projectId, userId, false) },
    })
  }

  return (
    <Panel
      title={`You are ${role === 'viewer' ? 'a viewer' : 'an editor'} in ${projectName}`}
      subtitle={ROLE_SENTENCE[role]}
      right={
        <button
          type="button"
          onClick={handleDismiss}
          aria-label="Dismiss the welcome card"
          className="flex h-6 w-6 items-center justify-center rounded-sm transition-colors hover:bg-[var(--surface-hover)] text-fg-tertiary"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      }
    >
      <div className="flex flex-col gap-3 px-4 py-3">
        {/* Who to ask, by name. Until the roster answers, nothing rather than
            a placeholder that turns into names a moment later. */}
        {owners && (
          <p className="m-0 text-body-sm text-fg-secondary" data-testid="newcomer-contacts">
            Owners: {owners}.
            {editors && <> Editors: {editors}.</>}
          </p>
        )}
        <ol aria-label="Where to start" className="m-0 grid list-none gap-2 p-0 sm:grid-cols-3">
          <NewcomerAction
            icon={<Search className="h-4 w-4" aria-hidden="true" />}
            action={
              <button
                type="button"
                onClick={() => setPaletteOpen(true)}
                className="text-left font-medium text-accent hover:underline"
              >
                Find an event
              </button>
            }
            hint="Ctrl+K (⌘K on a Mac) searches events by name, from any page."
          />
          <NewcomerAction
            icon={<BellRing className="h-4 w-4" aria-hidden="true" />}
            action={
              <Link
                to={`${getAlertingPath(slug)}?status=${INBOX_ALL_STATUS_PARAM}`}
                className="font-medium text-accent no-underline hover:underline"
              >
                Open the incidents
              </Link>
            }
            hint="What the project's alerts were about, and what was done."
          />
          <NewcomerAction
            icon={<Eye className="h-4 w-4" aria-hidden="true" />}
            action={
              <Link
                to={projectPath(currentOrgSlug(), slug, '/events')}
                className="font-medium text-accent no-underline hover:underline"
              >
                Watch the events you work with
              </Link>
            }
            hint="Open an event and press Watch: its signals, comments and changes then come to you alone, not only to the project's alert destinations."
          />
        </ol>
        {startHere && (
          <p className="m-0 flex items-center gap-1.5 text-body-sm">
            <BookOpen className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" aria-hidden="true" />
            <Link to={docRoute(slug, 'project', startHere.path)} className="text-accent no-underline hover:underline">
              Read the project&apos;s note: {startHere.title || 'Start here'}
            </Link>
          </p>
        )}
      </div>
    </Panel>
  )
}

function NewcomerAction({ icon, action, hint }: { icon: ReactNode; action: ReactNode; hint: string }) {
  return (
    <li className="flex items-start gap-2.5 rounded-md border px-3 py-2.5 border-border-subtle">
      <span className="mt-0.5 shrink-0 text-fg-tertiary">{icon}</span>
      <div className="flex min-w-0 flex-col gap-0.5 text-body-sm">
        {action}
        <span className="text-caption text-fg-tertiary">{hint}</span>
      </div>
    </li>
  )
}
