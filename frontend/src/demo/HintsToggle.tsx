import { Eye, EyeOff } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { HINTS_LABEL } from './hintsLabel'

/**
 * The one "mute the demo's on-page hints" control. The strip and the guide
 * card both offer it, so the label, icon and meaning are one thing: "Hide
 * hints" while they show, "Show hints" once muted.
 */
export function HintsToggle({
  muted,
  onMute,
  onUnmute,
  stopPropagation = false,
}: {
  muted: boolean
  onMute: () => void
  onUnmute: () => void
  /** The guide is portalled beside its control: a click must not reach that row. */
  stopPropagation?: boolean
}) {
  const Icon = muted ? Eye : EyeOff
  return (
    <Button
      type="button"
      variant="ghost"
      size="xs"
      className="text-fg-subtle"
      onClick={(event) => {
        if (stopPropagation) event.stopPropagation()
        if (muted) onUnmute()
        else onMute()
      }}
    >
      <Icon className="h-3 w-3" aria-hidden="true" />
      {muted ? HINTS_LABEL.show : HINTS_LABEL.hide}
    </Button>
  )
}
