import type { Dispatch, ReactNode, SetStateAction } from 'react'

import { Button } from '@/components/ui/button'
import {
  INBOX_MUTE_CHOICES,
  muteChoiceName,
  muteChoiceUntilIso,
  muteName,
  unmuteName,
} from '@/lib/mutePresets'
import { cn } from '@/lib/utils'
import type { AlertInboxAction, AlertInboxGroup } from '@/types'

import { INBOX_ACTION_CAPTIONS } from '../inboxActionCopy'

interface IncidentCardActionsProps {
  group: AlertInboxGroup
  target: string
  isPending: boolean
  muteOpen: boolean
  setMuteOpen: Dispatch<SetStateAction<boolean>>
  onRunAction: (action: AlertInboxAction, mutedUntil?: string | null) => void
  captionId: string
}

export function IncidentCardActions({
  group,
  target,
  isPending,
  muteOpen,
  setMuteOpen,
  onRunAction,
  captionId,
}: IncidentCardActionsProps) {
  const isMuted = group.status === 'muted'

  return (
    <>
      <div className="order-1 flex basis-full flex-wrap items-start gap-1">
        {/* FIXED SLOTS. Ack and Reopen used to be conditional, so open rows
            read [Ack][Resolve][Mute][False positive] and muted rows read
            [Resolve][Mute][False positive][Reopen] — row 1's Mute overlapped
            row 3's False positive at the same x, and clicking down the list
            turned a snooze into the destructive action. Every
            slot now renders on every row; the inapplicable one is disabled.

            Each slot is a fixed-width column holding its button, so the
            buttons sit at the same x on every row. What the action does is
            the button's `title` and accessible description. */}
        <ActionSlot caption={INBOX_ACTION_CAPTIONS.acknowledge} captionId={`${captionId}-ack`}>
          <Button
            size="sm"
            // Filled only while it is the move on offer: a disabled solid
            // accent button on a handled card read as a call to action.
            variant={group.status === 'open' ? 'default' : 'outline'}
            className="max-sm:h-9 max-sm:px-3"
            title={INBOX_ACTION_CAPTIONS.acknowledge}
            aria-label={`Acknowledge ${target}`}
            aria-describedby={`${captionId}-ack`}
            disabled={isPending || group.status !== 'open'}
            onClick={() => onRunAction('acknowledge')}
          >
            {/* The word the bulk bar uses too — one action, one label. */}
            Acknowledge
          </Button>
        </ActionSlot>
        {/* Quieter than its neighbours: it does what Acknowledge does and
            files the incident as Resolved instead, so it is the one a reader
            from a message least needs to weigh. Its slot stays. */}
        <ActionSlot caption={INBOX_ACTION_CAPTIONS.resolve} captionId={`${captionId}-resolve`}>
          <Button
            size="sm"
            variant="ghost"
            className="max-sm:h-9 max-sm:px-3"
            title={INBOX_ACTION_CAPTIONS.resolve}
            aria-label={`Resolve ${target}`}
            aria-describedby={`${captionId}-resolve`}
            disabled={isPending || group.status === 'resolved'}
            onClick={() => onRunAction('resolve')}
          >
            Resolve
          </Button>
        </ActionSlot>
        <ActionSlot caption={INBOX_ACTION_CAPTIONS.mute} captionId={`${captionId}-mute`}>
          <Button
            size="sm"
            variant="outline"
            className="max-sm:h-9 max-sm:px-3"
            aria-expanded={muteOpen}
            // Two WHOLE names, not one verb fragment glued to the target: the
            // "Mute <target>" half is the vocabulary the Monitors surfaces
            // announce too, so it comes from the shared module, while
            // "Change mute on <target>" stays a literal here. This surface is
            // the only one that can change a mute in place — a muted rule gets
            // a direct Unmute on both Monitors surfaces — so that half has no
            // second surface to drift from and hosting it in `mutePresets`
            // would push inbox-only state into their module. The asymmetry is
            // deliberate; the slot below is written the same way for the same
            // reason.
            aria-label={isMuted ? `Change mute on ${target}` : muteName(target)}
            title={INBOX_ACTION_CAPTIONS.mute}
            aria-describedby={`${captionId}-mute`}
            disabled={isPending}
            onClick={() => setMuteOpen(current => !current)}
          >
            {isMuted ? 'Change mute' : 'Mute incident'}
          </Button>
        </ActionSlot>
        {/* The undo for a mute is named Unmute. The backend's `reopen` clears
            status AND `muted_until`, which is exactly un-muting — but it was
            labelled "Reopen", a word that does a second, different job on a
            resolved card, and "Unmute" appeared nowhere on the page while
            MonitorDetailPage had a literal Unmute button for the other mute
            system.

            Only the Unmute half is imported from `@/lib/mutePresets`. "Reopen
            <target>" is this surface's own word for lifting acknowledge,
            resolve and false-positive — it is not mute vocabulary and must
            never move into the mute module, or a rename there would silently
            relabel three non-mute actions. */}
        <ActionSlot
          caption={isMuted ? INBOX_ACTION_CAPTIONS.unmute : INBOX_ACTION_CAPTIONS.reopen}
          captionId={`${captionId}-reopen`}
          // The slot and its caption hide together on an open card.
          hidden={group.status === 'open'}
        >
          <Button
            size="sm"
            variant="outline"
            aria-label={isMuted ? unmuteName(target) : `Reopen ${target}`}
            aria-describedby={`${captionId}-reopen`}
            title={isMuted ? INBOX_ACTION_CAPTIONS.unmute : INBOX_ACTION_CAPTIONS.reopen}
            disabled={isPending || group.status === 'open'}
            // On an open card the slot is KEPT, so False positive stays at the
            // same x on every row, but not drawn: a greyed
            // "Reopen" on an open incident read as an available action.
            className={cn(
              'max-sm:h-9 max-sm:px-3',
              group.status === 'open' && 'invisible',
            )}
            onClick={() => onRunAction('reopen')}
          >
            {isMuted ? 'Unmute' : 'Reopen'}
          </Button>
        </ActionSlot>
        {/* Separated and confirmed: it is the only control on the page that
            changes DETECTION, permanently, and it sat 4px from Mute. */}
        {/* On a phone it gets a row of its own: with 36px buttons the row
            wraps anyway, and wrapping False positive in directly after
            Reopen put a permanent action one mis-tap from a reversible one.
            From `sm` up it sits inline behind its divider. */}
        <span
          className="mt-1 basis-full border-t pt-2 sm:ml-1 sm:mt-0 sm:basis-auto sm:border-l sm:border-t-0 sm:pl-2 sm:pt-0 border-border-subtle"
        >
          <ActionSlot
            caption={INBOX_ACTION_CAPTIONS.false_positive}
            captionId={`${captionId}-fp`}
          >
            <Button
              size="sm"
              variant="outline"
              className="text-destructive max-sm:h-9 max-sm:px-3"
              aria-label={`Mark ${target} as a false positive`}
              aria-describedby={`${captionId}-fp`}
              title={INBOX_ACTION_CAPTIONS.false_positive}
              disabled={isPending || group.status === 'false_positive'}
              onClick={() => onRunAction('false_positive')}
            >
              False positive
            </Button>
          </ActionSlot>
        </span>
      </div>

      {muteOpen && (
        <div className="order-1 flex basis-full flex-wrap items-center gap-1 text-body-sm text-fg-tertiary">
          {/* Durations on the buttons, not a silent constant in the mutation:
              every mute was 7 days and nothing said so.

              INBOX_MUTE_CHOICES, not MUTE_PRESETS: the open-ended choice is
              offered HERE and only here. An incident with a NULL `muted_until`
              is muted forever; a RULE with a NULL `muted_until` is not muted at
              all (`is_rule_muted`), so the same button on the Monitors surfaces
              would do the opposite of its label. The list is
              composed in the shared module so this file cannot grow its own
              wording for it — and the SENTENCE each button is
              announced by comes from that module too, not just the list, so
              this surface cannot drift from the other two by rewording one
              `aria-label` in place. */}
          <span>{isMuted ? 'Change mute on this incident to' : 'Mute this incident for'}</span>
          {INBOX_MUTE_CHOICES.map(choice => (
            <Button
              key={choice.label}
              size="sm"
              variant="outline"
              className="max-sm:h-9 max-sm:px-3"
              // The open-ended button's visible face and its accessible name
              // differ on purpose, and the reason now lives with the branch
              // that makes them differ — see `muteChoiceName`.
              // This is the only surface that can reach that branch at all: it
              // is the only one that maps INBOX_MUTE_CHOICES.
              aria-label={muteChoiceName(target, choice)}
              disabled={isPending}
              onClick={() => onRunAction('mute', muteChoiceUntilIso(choice))}
            >
              {choice.label}
            </Button>
          ))}
        </div>
      )}
    </>
  )
}

/**
 * One fixed-width action slot: the button, and under it what it does.
 *
 * The width belongs to the slot, so a longer caption wraps inside it instead of
 * pushing the next button along: the buttons keep the same x on every row,
 * which is what the fixed slots exist for. `hidden` keeps the space and hides
 * both halves, as the Reopen slot does on an open card.
 */
function ActionSlot({
  caption,
  captionId,
  hidden = false,
  children,
}: {
  caption: string
  captionId: string
  hidden?: boolean
  children: ReactNode
}) {
  return (
    <div className={cn('flex flex-col items-start sm:min-w-[6.5rem]', hidden && 'invisible max-sm:hidden')}>
      {children}
      {/* sr-only, not drawn: a hint under every button of every card was a wall
          of grey text. The caption is the button's tooltip and accessible
          description; the linked card also gets one visible line above it. */}
      <span id={captionId} className="sr-only">
        {caption}
      </span>
    </div>
  )
}
