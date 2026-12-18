import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

/**
 * The dashed hint box: a hint, a "nothing configured yet" line or an inline
 * call to action inside a section. One radius (`rounded-card`), one padding
 * (`p-3`, `p-4` with `size="lg"`), so the ten hand-built dashed boxes stop
 * differing. Not for "no data" in a panel (InlineEmpty / EmptyState size="sm").
 */
export function DashedNote({
  children,
  size = 'default',
  className,
}: {
  children: ReactNode
  size?: 'default' | 'lg'
  className?: string
}) {
  return (
    <div
      data-slot="dashed-note"
      className={cn(
        'rounded-card border border-dashed border-border text-body-sm text-fg-secondary',
        size === 'lg' ? 'p-4' : 'p-3',
        className,
      )}
    >
      {children}
    </div>
  )
}

/**
 * One muted line for "nothing here" inside a list or card body, where an
 * EmptyState (icon, title) is too tall: "No destinations yet." Keep it to one
 * sentence; if it needs an action, use EmptyState size="sm".
 */
export function InlineEmpty({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p data-slot="inline-empty" className={cn('px-4 py-6 text-center text-body-sm text-fg-tertiary', className)}>
      {children}
    </p>
  )
}
