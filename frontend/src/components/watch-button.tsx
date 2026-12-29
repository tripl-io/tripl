import { Bell, BellOff, ChevronDown, Eye, EyeOff } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useSubscription } from '@/hooks/useSubscription'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import type { SubscriptionEntityType, SubscriptionReason } from '@/types'

const REASON_LABEL: Record<SubscriptionReason, string> = {
  author: 'you created it',
  owner: 'you own it',
  commenter: 'you commented',
  reviewer: 'you review it',
  manual: 'you chose to watch it',
}

const ENTITY_NOUN: Record<SubscriptionEntityType, string> = {
  event: 'event',
  event_type: 'event type',
  metric: 'metric',
  branch: 'branch',
}

function watchTitle(entityType: SubscriptionEntityType, watching: boolean, reasons: readonly SubscriptionReason[]) {
  const noun = ENTITY_NOUN[entityType]
  if (!watching) return `Get notified about comments, signals and changes on this ${noun}`
  const why = reasons.map(reason => REASON_LABEL[reason]).filter(Boolean)
  return why.length > 0
    ? `Watching because ${why.join(', ')}. Click to mute or unwatch.`
    : `Watching this ${noun}. Click to mute or unwatch.`
}

/**
 * Watch / Mute / Unwatch on an event, event type, metric or branch page.
 * Watching sends the reader notifications about the entity (comments, signals,
 * reviews); authors, owners, commenters and reviewers start out watching.
 * While watching, a menu offers Mute / Unmute and Unwatch.
 * Hidden until the state is known, so it never flips under the pointer.
 */
export function WatchButton({
  slug,
  entityType,
  entityId,
  size = 'default',
}: {
  slug: string | undefined
  entityType: SubscriptionEntityType
  entityId: string | undefined
  size?: 'default' | 'sm'
}) {
  const { state, isPending, setWatching, setMuted } = useSubscription(slug, entityType, entityId)
  const { notifyStepCompleted } = useDemoScenarioActions()
  if (!state) return null
  const watching = state.watching
  if (watching) {
    const muted = state.muted
    const TriggerIcon = muted ? BellOff : Eye
    return (
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="outline"
            size={size}
            title={
              muted
                ? `Muted: this ${ENTITY_NOUN[entityType]} does not notify you. Comment mentions still do.`
                : watchTitle(entityType, true, state.reasons)
            }
            disabled={isPending}
          >
            <TriggerIcon aria-hidden="true" />
            {muted ? 'Muted' : 'Watching'}
            <ChevronDown aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => setMuted(!muted)}>
            {muted ? <Bell aria-hidden="true" /> : <BellOff aria-hidden="true" />}
            {muted ? 'Unmute' : 'Mute'}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setWatching(false)}>
            <EyeOff aria-hidden="true" />
            Unwatch
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    )
  }
  return (
    // The demo's "press Watch" step rings the button on an event page; it stays
    // quiet outside the demo and once the reader watches.
    <ScenarioCoachMark step="added-to-project/watch" when={entityType === 'event'}>
      <Button
        type="button"
        variant="outline"
        size={size}
        title={watchTitle(entityType, false, state.reasons)}
        disabled={isPending}
        onClick={() => setWatching(true, () => notifyStepCompleted('added-to-project/watch'))}
      >
        <Eye aria-hidden="true" />
        Watch
      </Button>
    </ScenarioCoachMark>
  )
}

/**
 * Mute on an event's discussion: the thread stays visible, but its new
 * comments stop notifying the reader. Mentions still reach them.
 */
export function ThreadMuteToggle({ slug, eventId }: { slug: string; eventId: string }) {
  const { state, isPending, setMuted } = useSubscription(slug, 'event', eventId)
  if (!state) return null
  const muted = state.muted
  const Icon = muted ? BellOff : Bell
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="h-7 gap-1.5 px-2 text-caption font-normal text-fg-tertiary"
      title={
        muted
          ? 'Muted: new comments here do not notify you. Mentions still do.'
          : 'Stop notifications about new comments in this thread'
      }
      disabled={isPending}
      onClick={() => setMuted(!muted)}
    >
      <Icon aria-hidden="true" />
      {muted ? 'Unmute' : 'Mute'}
    </Button>
  )
}
