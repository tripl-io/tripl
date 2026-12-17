import type { ComponentProps } from 'react'
import { cn } from '@/lib/utils'

/**
 * The shell of a getting-started hint: the slim "almost set up" bar, the demo
 * welcome row. One radius, padding and border per tone, so the onboarding
 * surfaces read as one family. `accent` is for the one hint that invites a
 * click now; `neutral` for the quiet ones.
 */
export function GuideCard({
  tone = 'neutral',
  className,
  ...props
}: ComponentProps<'section'> & { tone?: 'neutral' | 'accent' }) {
  return (
    <section
      data-slot="guide-card"
      className={cn(
        'flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-card border px-4 py-2.5',
        tone === 'accent' ? 'border-accent bg-accent-soft' : 'border-border-subtle bg-bg-sunken',
        className,
      )}
      {...props}
    />
  )
}
