import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus, X } from 'lucide-react'
import { Panel } from '@/components/settings/kit'
import { eventTypeOwnersApi } from '@/api/eventTypeOwners'
import { usersApi } from '@/api/users'
import type { EventType, EventTypeOwner } from '@/types'
import { useConfirm } from '@/hooks/useConfirm'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/ui/icon-button'
import { Skeleton } from '@/components/ui/skeleton'
import { ErrorState } from '@/components/error-state'
import { Chip } from '@/components/primitives/chip'
import { getErrorMessage } from '@/lib/utils'
import {
  eventTypeOwnersKey,
  projectEventTypeOwnersKey,
  projectMembersQueryOptions,
  usersKey,
} from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { useCanWriteProject } from '@/lib/permissions'
import { projectCandidates, type ProjectCandidate } from '@/lib/projectCandidates'
import { useOrgDefaultProjectRole } from '@/hooks/useOrgDefaultProjectRole'
import { UserAvatar } from '@/components/ui/user-avatar'
import { ROW_ICON_DANGER_CLASS } from './eventTypeHelpers'
import { SSelect } from './EventTypeFormPrimitives'

// ─────────────────────────── Owners editor ───────────────────────────

export function OwnersEditor({ slug, eventType }: { slug: string; eventType: EventType }) {
  const qc = useQueryClient()
  const canWrite = useCanWriteProject()
  const [selectedUserId, setSelectedUserId] = useState('')
  const { confirm, dialog } = useConfirm()
  const ownerSelectId = useId()

  const ownersQuery = useQuery({
    queryKey: eventTypeOwnersKey(slug, eventType.id),
    queryFn: () => eventTypeOwnersApi.list(slug, eventType.id),
    // Rendered in the card, with a retry.
    meta: SILENT_ERROR_META,
  })
  const owners = ownersQuery.data ?? []
  // Until the list answers, "no owners" would be a guess about who can merge.
  const ownersKnown = ownersQuery.data !== undefined
  // Only the project's members, and the organization's owners and admins who
  // see every project without a member row, can own its event types: anyone else cannot see the
  // project, and the server refuses them.
  const { data: members } = useQuery(projectMembersQueryOptions(slug))
  const { data: users } = useQuery({ queryKey: usersKey(), queryFn: () => usersApi.list() })
  // Members with no row can own event types too when the organization's
  // default access gives them the project (F20 PR15).
  const defaultProjectRole = useOrgDefaultProjectRole()

  // Both errors render in the card: an editor hitting the owner-only endpoint
  // used to get nothing at all.
  const addMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (userId: string) => eventTypeOwnersApi.add(slug, eventType.id, userId),
    onSuccess: () => {
      // The project prefix: this type's owners AND the list's project-wide
      // owners, which the Status column reads.
      qc.invalidateQueries({ queryKey: projectEventTypeOwnersKey(slug) })
      setSelectedUserId('')
    },
  })

  const removeMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (ownerId: string) => eventTypeOwnersApi.remove(slug, eventType.id, ownerId),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectEventTypeOwnersKey(slug) }),
  })

  // Removing an owner changes who has to approve a merge, and the X sits 12px
  // from the email it belongs to — one mis-hit was enough.
  const handleRemove = async (owner: EventTypeOwner) => {
    addMut.reset()
    removeMut.reset()
    const who = owner.user_name || owner.user_email
    const remaining = owners.length - 1
    const ok = await confirm({
      title: 'Remove owner',
      message:
        remaining > 0
          ? `Remove ${who} as an owner of ${eventType.display_name}? Merges touching this type will no longer need their approval.`
          : `Remove ${who} as an owner of ${eventType.display_name}? It has no other owner, so anyone will be able to merge changes to this type.`,
      confirmLabel: 'Remove',
      variant: 'danger',
    })
    if (ok) removeMut.mutate(owner.id)
  }

  const ownerUserIds = new Set(owners.map((o: EventTypeOwner) => o.user_id))
  const availableUsers = projectCandidates(members, users, defaultProjectRole).filter((m) => !ownerUserIds.has(m.user_id))
  const ownerError = addMut.isError ? addMut.error : removeMut.isError ? removeMut.error : null

  return (
    <Panel
      className="mb-3"
      title="Owners"
      subtitle="Owners gate branch merges that touch this event type."
      right={
        <Chip tone="accent" size="xs">
          gates merge
        </Chip>
      }
    >
      {dialog}
      <div className="flex flex-col gap-3 px-4 py-3.5">
        {ownersQuery.isLoadingError ? (
          <ErrorState
            compact
            title="Couldn't load owners"
            error={ownersQuery.error}
            onRetry={() => { void ownersQuery.refetch() }}
          />
        ) : !ownersKnown ? (
          <div aria-busy="true" aria-label="Loading owners">
            <Skeleton className="h-8 w-full" />
          </div>
        ) : owners.length === 0 ? (
          <p className="m-0 text-body-sm text-fg-tertiary">
            No owners — anyone can merge a branch touching this type.
          </p>
        ) : (
          <div className="flex flex-wrap gap-2">
            {owners.map((owner: EventTypeOwner) => (
              <span
                key={owner.id}
                className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 border border-border bg-background"
              >
                <UserAvatar name={owner.user_name || owner.user_email} size={18} />
                <span className="text-body-sm font-medium">{owner.user_name || owner.user_email}</span>
                <span className="mono text-micro text-fg-tertiary">
                  {owner.user_email}
                </span>
                {canWrite && (
                  <IconButton
                    label={`Remove owner ${owner.user_name || owner.user_email}`}
                    tooltip="Remove owner"
                    className={ROW_ICON_DANGER_CLASS}
                    disabled={removeMut.isPending}
                    onClick={() => { void handleRemove(owner) }}
                  >
                    <X className="size-3" />
                  </IconButton>
                )}
              </span>
            ))}
          </div>
        )}
        {canWrite && ownersKnown && availableUsers.length > 0 && (
          <div className="flex flex-wrap gap-2">
            <div className="max-w-[320px] min-w-0 flex-1">
              <SSelect
                id={ownerSelectId}
                ariaLabel="New owner"
                value={selectedUserId}
                onChange={setSelectedUserId}
                options={[
                  { value: '', label: 'Select user…' },
                  ...availableUsers.map((m: ProjectCandidate) => ({
                    value: m.user_id,
                    label: `${m.name || m.email} · ${m.email}`,
                  })),
                ]}
              />
            </div>
            <Button
              variant="outline"
              size="sm"
              disabled={!selectedUserId || addMut.isPending}
              onClick={() => {
                removeMut.reset()
                addMut.mutate(selectedUserId)
              }}
            >
              <Plus className="size-3" />
              Add owner
            </Button>
          </div>
        )}
        {ownerError && (
          <p role="alert" className="m-0 text-body-sm text-destructive">
            {addMut.isError ? 'Could not add the owner' : 'Could not remove the owner'}:{' '}
            {getErrorMessage(ownerError)}
          </p>
        )}
      </div>
    </Panel>
  )
}
