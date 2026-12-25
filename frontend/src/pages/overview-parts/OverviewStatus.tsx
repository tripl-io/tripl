import { Fragment, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { currentOrgSlug, getAlertingPath, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'
import type { StartHereAction } from '@/lib/startHere'

/**
 * The one-line answer to "is everything OK?" under the title: open
 * signals, incidents still owed an answer, failing scans, alert destinations
 * whose deliveries fail and source health,
 * each linking where it is dealt with. A clause whose data has not arrived is
 * left out rather than guessed.
 */
export function OverviewStatus({
  slug,
  openIncidents,
  failingScans,
  failingDestinations,
  covered,
}: {
  slug: string
  openIncidents: number
  failingScans: number
  /** Enabled alert destinations whose latest delivery failed. */
  failingDestinations: number
  /** Start here actions on screen; their clauses are left out of this line. */
  covered: ReadonlySet<StartHereAction['id']>
}) {
  const linkClass = 'text-accent'
  const parts: ReactNode[] = []
  // Open signals and source health are not here: the stat strip right under
  // this line carries the signal count, and a stale or failing source gets its
  // own banner, so the same facts would be said three times.
  if (openIncidents > 0 && !covered.has('incidents')) {
    parts.push(
      <Link to={getAlertingPath(slug)} className={linkClass}>
        {countOf(openIncidents, 'open incident', 'open incidents')} from alert rules
      </Link>,
    )
  }
  if (failingScans > 0 && !covered.has('scans')) {
    parts.push(
      <Link to={projectPath(currentOrgSlug(), slug, '/scans')} className={linkClass}>
        {countOf(failingScans, 'failing scan', 'failing scans')}
      </Link>,
    )
  }
  // A broken destination means incidents fire and nobody hears them, so it sits
  // next to the failing scans rather than only on the Alerting page.
  if (failingDestinations > 0 && !covered.has('destinations')) {
    parts.push(
      <Link to={getAlertingPath(slug)} className={linkClass}>
        {countOf(failingDestinations, 'broken destination', 'broken destinations')}
      </Link>,
    )
  }
  if (parts.length === 0) return null
  return (
    <span>
      {parts.map((part, index) => (
        <Fragment key={index}>
          {index > 0 && ' · '}
          {part}
        </Fragment>
      ))}
    </span>
  )
}
