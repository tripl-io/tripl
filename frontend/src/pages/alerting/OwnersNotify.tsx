import { useMutation } from '@tanstack/react-query'
import { Bell } from 'lucide-react'

import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { Button } from '@/components/ui/button'
import { getErrorMessage } from '@/lib/utils'
import type { AskedOwner, MetricScopeType, SignalOwnerRef } from '@/types'

import { notifyOwnersResultSummary, ownerSourceOf, ownersLabel } from './ownerNotifications'

/**
 * "Event type owners: @anna, @oleg" (or a metric's "Owner: @anna") and, for an
 * editor, a "Notify owners now" button that asks them to look, now.
 * Shared by the incident card and the drilldown's Signal card.
 */
export function OwnersNotify({
  owners,
  scopeType,
  canNotify,
  notify,
  target,
  className,
}: {
  owners: readonly SignalOwnerRef[] | null | undefined
  /** The scope the owners were resolved from: a metric's owner, else event type owners. */
  scopeType: MetricScopeType
  /** False hides the button (a viewer, or a signal its incident owns). */
  canNotify: boolean
  notify: () => Promise<AskedOwner[]>
  /** What the button acts on, for its accessible name ("… for checkout_completed"). */
  target: string
  className?: string
}) {
  const mutation = useMutation({ meta: SILENT_ERROR_META, mutationFn: notify })
  const label = ownersLabel(owners, ownerSourceOf(scopeType))
  if (!label) return null

  return (
    <div className={className} data-testid="owners-notify">
      <div className="flex flex-wrap items-center gap-2 text-body-sm">
        <span className="text-fg-secondary">{label}</span>
        {canNotify && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={mutation.isPending}
            aria-label={`Notify owners of ${target} now`}
            onClick={() => mutation.mutate()}
          >
            <Bell aria-hidden="true" />
            {mutation.isPending ? 'Notifying…' : 'Notify owners now'}
          </Button>
        )}
      </div>
      <p role="status" className="m-0 mt-1 text-body-sm text-fg-tertiary empty:hidden">
        {mutation.isSuccess ? notifyOwnersResultSummary(mutation.data) : ''}
      </p>
      {mutation.isError && (
        <p role="alert" className="m-0 mt-1 text-body-sm text-destructive">
          Could not notify owners: {getErrorMessage(mutation.error)}
        </p>
      )}
    </div>
  )
}
