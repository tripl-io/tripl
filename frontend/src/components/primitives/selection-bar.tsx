import type { ReactNode, Ref } from 'react'
import { cn } from '@/lib/utils'

/**
 * The floating bulk-action bar shown while rows are selected: a full-width
 * bar pinned to the bottom edge on a phone (clearing the home indicator), a
 * floating pill centred above the content from `sm`. The page reserves room
 * under its list while it is open. Put the count first, then actions
 * (`Button size="sm"`), the clear action last. Renders nothing for
 * `selectedCount` 0.
 */
export function SelectionBar({
  selectedCount,
  label = 'Bulk actions',
  children,
  className,
  barRef,
}: {
  selectedCount: number
  /** Accessible name of the region. */
  label?: string
  children: ReactNode
  className?: string
  /** For a page that measures the bar to reserve room under its list. */
  barRef?: Ref<HTMLDivElement>
}) {
  if (selectedCount <= 0) return null
  return (
    <div
      ref={barRef}
      role="region"
      aria-label={label}
      data-slot="selection-bar"
      className={cn(
        'fixed inset-x-0 bottom-0 z-(--z-bar) flex flex-wrap items-center justify-center gap-2.5 border-t border-border-strong bg-bg-elevated px-3 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] shadow-lg',
        'sm:inset-x-auto sm:bottom-[18px] sm:left-1/2 sm:w-max sm:max-w-[calc(100vw-2rem)] sm:-translate-x-1/2 sm:rounded-card sm:border sm:py-1.5 sm:pl-3.5 sm:pr-2',
        className,
      )}
    >
      <span className="text-body-sm text-fg-secondary">
        <span className="tnum font-semibold text-fg">{selectedCount}</span> selected
      </span>
      {children}
    </div>
  )
}
