import type { ReactNode } from 'react'
import { TrifoldMark } from '@/components/states/brand-mark'
import { cn } from '@/lib/utils'

/**
 * The one shell of the sign-in, invite and verify screens: the accent wash,
 * the product mark, and room for one card. The sign-in page passes `wide` to
 * lay a pitch beside its card from lg.
 *
 * Top-aligned, not centred: centring re-placed the card every time a mode
 * changed its height, so the tab just clicked moved out from under the pointer.
 * Theme tokens throughout, so a light-theme user with a violet accent is not
 * dropped on a dark splash.
 */
export function AuthShell({ children, wide = false }: { children: ReactNode; wide?: boolean }) {
  return (
    <div className="min-h-dvh bg-[radial-gradient(circle_at_top_left,var(--accent-soft),transparent_32%)] bg-bg text-fg">
      <div
        className={cn(
          'mx-auto min-h-dvh px-6 py-10',
          wide
            ? 'grid max-w-6xl content-start items-start gap-8 lg:grid-cols-[1.15fr_0.85fr] lg:pt-[12dvh]'
            : 'flex max-w-md flex-col gap-6 sm:pt-[12dvh]',
        )}
      >
        {/* The product's mark, as the sidebar draws it: above the card on a
            phone, top-left of the page from lg. */}
        <div className={cn('flex items-center gap-2', wide && 'order-first lg:col-span-2 lg:order-none')}>
          <TrifoldMark size={24} />
          {/* A logo, not UI text: drawn at the sidebar wordmark's fixed 18px. */}
          <span className="font-bold leading-none tracking-[-0.045em] text-fg" style={{ fontSize: 18 }}>
            tripl
          </span>
        </div>
        {children}
      </div>
    </div>
  )
}

/** The card of a narrow AuthShell: heading, body, actions. */
export function AuthCard({ children }: { children: ReactNode }) {
  return (
    <div className="space-y-4 rounded-card border border-border bg-bg-elevated p-6 shadow-lg">
      {children}
    </div>
  )
}
