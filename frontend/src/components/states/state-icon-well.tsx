import type { LucideIcon } from 'lucide-react'
import { cn } from '@/lib/utils'

export type StateIconSize = 'default' | 'sm'
export type StateIconTone = 'neutral' | 'danger'

/**
 * The round icon well behind EmptyState and ErrorState: one set of tokens and
 * one icon-to-well proportion, keyed by size and tone. `default` is the page
 * form (48px), `sm` the in-panel form (40px). The icon is 20px in both, so the
 * glyph does not change size between forms.
 */
export function StateIconWell({
  icon: Icon,
  size = 'default',
  tone = 'neutral',
  className,
}: {
  icon: LucideIcon
  size?: StateIconSize
  tone?: StateIconTone
  className?: string
}) {
  return (
    <div
      data-slot="state-icon-well"
      data-size={size}
      data-tone={tone}
      className={cn(
        'flex shrink-0 items-center justify-center rounded-full',
        size === 'sm' ? 'size-10' : 'size-12',
        tone === 'danger' ? 'bg-destructive/10 text-destructive' : 'bg-bg-sunken text-fg-tertiary',
        className,
      )}
    >
      <Icon className="size-5" aria-hidden="true" />
    </div>
  )
}
