import type { ButtonHTMLAttributes } from 'react'

import { cn } from '@/lib/utils'

/**
 * The quiet text link that opens a panel under an inbox card (Summary,
 * Reproduce, Add note, Show what was sent). One class string so the four read
 * as one row and a restyle touches one place.
 */
export function InboxLinkButton({
  className,
  type = 'button',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type={type}
      className={cn(
        'inline-flex min-h-9 items-center text-body-sm text-fg-tertiary underline underline-offset-2 hover:text-foreground sm:min-h-0',
        className,
      )}
      {...props}
    />
  )
}

/**
 * Layout hints for what a link opens: the panel drops to its own full-width
 * line under the link row (and under the action buttons, which are order-1).
 */
export const INBOX_PANEL_CLASS = 'order-2 basis-full min-w-0'

/**
 * For a panel that sits right after its own link in the DOM (Summary,
 * Reproduce): no order, so visual order equals focus order.
 */
export const INBOX_INLINE_PANEL_CLASS = 'basis-full min-w-0'
