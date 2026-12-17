import { ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

/**
 * The chevron of an expandable row, accordion or collapsible section: points
 * down when closed, up when open, with the same 150ms turn everywhere.
 *
 * Controlled: `<DisclosureChevron open={open} />`. Inside a Radix trigger
 * (Collapsible, Accordion) omit `open`; it follows the trigger's
 * `data-state="open"`. Decorative: the trigger carries `aria-expanded`.
 */
export function DisclosureChevron({ open, className }: { open?: boolean; className?: string }) {
  return (
    <ChevronDown
      aria-hidden="true"
      data-slot="disclosure-chevron"
      className={cn(
        'size-4 shrink-0 text-fg-tertiary transition-transform duration-150',
        open === undefined ? '[[data-state=open]_&]:rotate-180' : open && 'rotate-180',
        className,
      )}
    />
  )
}
