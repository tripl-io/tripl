import { Fragment } from 'react'
import { Link } from 'react-router-dom'
import type { DataSource } from '@/types'
import { dataSourceUsedBy } from './used-by-scans-model'
import { formatNumber } from '@/lib/format'

/**
 * The card's "Used by" line: the scans reading this source, each a link
 * to its scan page, so the delete's reach and the way back to a scan are both
 * on the card. Falls back to the bare count when the server sent no names.
 */
export function UsedByScans({ ds }: { ds: DataSource }) {
  const usedBy = dataSourceUsedBy(ds)
  if (!usedBy) return null
  const more = usedBy.more > 0 ? `and ${formatNumber(usedBy.more)} more` : null
  // A long comma-run wrapped mid-name across three lines and drowned the
  // card's chips: past two scans the names fold behind the count, one per line.
  if (usedBy.links.length > 2) {
    return (
      <details className="group basis-full text-caption text-fg-secondary">
        <summary className="cursor-pointer select-none hover:text-fg">{usedBy.label}</summary>
        <ul className="mt-1 space-y-0.5 pl-3">
          {usedBy.links.map((link) => (
            <li
              key={link.id}
              className="truncate"
              title={link.projectName ? `${link.name} (${link.projectName})` : link.name}
            >
              <Link to={link.href} className="hover:underline text-fg">
                {link.name}
              </Link>
              {link.projectName && <span className="text-fg-tertiary"> ({link.projectName})</span>}
            </li>
          ))}
          {more && <li className="text-fg-tertiary">{more}</li>}
        </ul>
      </details>
    )
  }
  return (
    <span className="text-caption text-fg-secondary">
      {usedBy.label}
      {usedBy.links.length > 0 && ': '}
      {usedBy.links.map((link, index) => (
        <Fragment key={link.id}>
          {index > 0 && ', '}
          <Link to={link.href} className="hover:underline text-fg whitespace-nowrap">
            {link.name}
          </Link>
          {link.projectName && (
            <>
              {' '}
              <span className="text-fg-tertiary">({link.projectName})</span>
            </>
          )}
        </Fragment>
      ))}
      {more && ` ${more}`}
    </span>
  )
}
