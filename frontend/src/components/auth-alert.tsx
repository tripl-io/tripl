import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

/**
 * The one error box of the sign-in, invite and verify screens. They each drew
 * their own: a bordered danger box on one, a bare red line on the others.
 */
export function AuthAlert({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p
      role="alert"
      className={cn(
        'rounded-lg border border-danger/25 bg-danger-soft px-3 py-2 text-body text-danger',
        className,
      )}
    >
      {children}
    </p>
  )
}
