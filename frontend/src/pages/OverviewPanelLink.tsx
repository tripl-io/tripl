import type { MouseEventHandler, ReactNode } from 'react'
import { Link } from 'react-router-dom'

/** Class of a link in a panel header or a bucket header: one look for all of Home. */
export const PANEL_LINK_CLASS =
  'rounded-md px-2 py-1 text-body-sm no-underline transition-colors hover:bg-[var(--surface-hover)] text-accent'

/**
 * The accent link a Home panel carries in its header. Five panels each copied
 * the class string, so a tweak to one left the others behind.
 */
export function PanelLink({
  to,
  onClick,
  children,
}: {
  to: string
  onClick?: MouseEventHandler<HTMLAnchorElement>
  children: ReactNode
}) {
  return (
    <Link to={to} onClick={onClick} className={PANEL_LINK_CLASS}>
      {children}
    </Link>
  )
}
