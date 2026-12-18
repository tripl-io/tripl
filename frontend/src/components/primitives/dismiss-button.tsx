import { X } from 'lucide-react'
import { IconButton } from '@/components/ui/icon-button'
import { cn } from '@/lib/utils'

/**
 * The one X that puts a hint card away (getting started, demo welcome, guide
 * strips). It has four copies before; the size and the hover are now one.
 * Pair it with a toast that offers Undo and names the way back.
 */
export function DismissButton({
  label,
  onClick,
  className,
}: {
  /** Accessible name and tooltip, e.g. "Dismiss getting-started checklist". */
  label: string
  onClick: () => void
  className?: string
}) {
  return (
    <IconButton
      label={label}
      size="icon-sm"
      onClick={onClick}
      className={cn('shrink-0 text-fg-tertiary', className)}
    >
      <X aria-hidden="true" />
    </IconButton>
  )
}
