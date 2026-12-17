import type { ReactNode } from 'react'
import { Info } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'

/** Shared by InfoTip and TermHint so the two icons cannot drift apart. */
export const INFO_ICON_DELAY_MS = 250
export const INFO_ICON_CLASS =
  'inline-flex shrink-0 items-center rounded-sm text-fg-tertiary outline-none transition-colors hover:text-fg focus-visible:text-fg focus-visible:ring-2 focus-visible:ring-[var(--accent)]'

/**
 * The one info-icon trigger behind InfoTip and TermHint: same 14px icon, same
 * tooltip delay, same focus ring. `children` is the trigger element (a button
 * or a link) built by the caller with `INFO_ICON_CLASS`; this wraps it in the
 * tooltip and carries its own provider, so it also renders outside the app's
 * root one (page tests mount without it).
 */
export function InfoIcon({
  content,
  children,
}: {
  content: ReactNode
  children: ReactNode
}) {
  return (
    <TooltipProvider delayDuration={INFO_ICON_DELAY_MS}>
      <Tooltip>
        <TooltipTrigger asChild>{children}</TooltipTrigger>
        <TooltipContent className="max-w-xs whitespace-normal">{content}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}

/** The glyph inside an {@link InfoIcon} trigger. */
export function InfoGlyph({ className }: { className?: string }) {
  return <Info className={cn('size-3.5', className)} aria-hidden="true" />
}
