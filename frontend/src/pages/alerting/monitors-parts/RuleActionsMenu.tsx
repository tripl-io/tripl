import { Bell, BellOff, History, MoreHorizontal, Trash2 } from 'lucide-react'

import { IconButton } from '@/components/ui/icon-button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { MUTE_PRESETS, muteChoiceName, muteUntilIso, unmuteName } from '@/lib/mutePresets'

/**
 * Replay, Mute and Delete, labelled, behind one "…".
 *
 * The row used to show five unlabelled icons, and Mute was a bell-with-slash
 * on every unmuted rule — which reads as "this is muted". Its durations opened
 * inline and pushed the whole row's columns sideways; in a menu they
 * take no room at all.
 *
 * The mute choices keep the Inbox's labels, "Mute <target> for <duration>",
 * because they are the same FUNCTIONS: `muteChoiceName` and `unmuteName` come
 * from `@/lib/mutePresets` alongside the durations, and only the
 * fixed durations are offered — a NULL `muted_until` UN-mutes a rule.
 */
export function RuleActionsMenu({
  ruleName,
  muted,
  isMutePending,
  isDeletePending,
  deleteImpact,
  onMute,
  onReplay,
  onDelete,
}: {
  ruleName: string
  muted: boolean
  isMutePending: boolean
  isDeletePending: boolean
  /** The shared cascade sentence, so the menu and its confirm count alike. */
  deleteImpact: string
  onMute: (mutedUntil: string | null) => void
  onReplay: () => void
  onDelete: () => void
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <IconButton variant="ghost" label={`More actions for ${ruleName}`}>
          <MoreHorizontal aria-hidden="true" />
        </IconButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" sideOffset={6} className="w-56">
        {/* The simulate step's second gesture: its ring is on this menu's
            trigger, and the item it opens onto was left for the visitor to find. */}
        <ScenarioCoachMark
          step="alerting/simulate"
          followUp
          when={ruleName === SCENARIO_SEEDED.firingRuleName}
          tag="Then click here"
          side="left"
        >
          <DropdownMenuItem onSelect={onReplay} aria-label={`Replay ${ruleName}`}>
            <History aria-hidden="true" />
            Replay
          </DropdownMenuItem>
        </ScenarioCoachMark>
        <DropdownMenuSeparator />
        {muted ? (
          <DropdownMenuItem
            disabled={isMutePending}
            onSelect={() => onMute(null)}
            aria-label={unmuteName(`rule ${ruleName}`)}
          >
            <Bell aria-hidden="true" />
            Unmute rule
          </DropdownMenuItem>
        ) : (
          <>
            <DropdownMenuLabel className="text-caption font-normal text-fg-subtle">Mute rule for</DropdownMenuLabel>
            {MUTE_PRESETS.map(preset => (
              <DropdownMenuItem
                key={preset.label}
                disabled={isMutePending}
                // MUTE_PRESETS' `ms` is `number`, so this call is statically
                // confined to the "for <duration>" branch of `muteChoiceName`.
                aria-label={muteChoiceName(`rule ${ruleName}`, preset)}
                onSelect={() => onMute(muteUntilIso(preset.ms))}
              >
                <BellOff aria-hidden="true" />
                {preset.label}
              </DropdownMenuItem>
            ))}
          </>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          variant="destructive"
          disabled={isDeletePending}
          aria-label={`Delete rule ${ruleName}`}
          onSelect={onDelete}
        >
          <Trash2 aria-hidden="true" />
          <span className="grid">
            Delete rule…
            <span className="text-caption text-fg-subtle">{deleteImpact}</span>
          </span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
