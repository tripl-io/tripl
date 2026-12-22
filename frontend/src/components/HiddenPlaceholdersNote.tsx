import { Link } from 'react-router-dom'

import { countOf } from '@/lib/plural'

/**
 * Said next to a Missing events count that leaves placeholder-named events out.
 * Reconciliation is where they are still listed.
 */
export function HiddenPlaceholdersNote({
  count,
  reconciliationPath,
}: {
  count: number
  reconciliationPath: string
}) {
  if (count <= 0) return null
  return (
    <span className="block text-caption text-fg-tertiary">
      {countOf(count, 'event', 'events')} with placeholder names hidden —{' '}
      <Link to={reconciliationPath} className="text-accent">
        see Reconciliation
      </Link>
      .
    </span>
  )
}
