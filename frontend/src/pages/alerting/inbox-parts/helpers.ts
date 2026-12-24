import { formatDateTime } from '@/lib/datetime'
import type { ScopeNavigationTarget } from '@/lib/monitoring'
import { joinNames } from '@/lib/projectContacts'
import type { AlertInboxGroup } from '@/types'

import { INBOX_LOOKBACK_DAYS } from '../inboxFilters'

/** How long the list reaches back, server-side (INBOX_LOOKBACK_DAYS).
 *
 *  Derived rather than spelled: the date filter's own bound reads the same
 *  constant, and the day those two disagreed would be the day the page promised
 *  a window its controls could not reach. */
export const LOOKBACK_LABEL = `last ${INBOX_LOOKBACK_DAYS} days`

/**
 * What the list actually covers, which is no longer only the window.
 *
 * The window is a window on DELIVERIES, and silencing an incident is the act of
 * stopping its deliveries — so a still-silenced incident used to fall out of the
 * list 30 days after somebody muted it, taking its own Unmute control with it.
 * The server now holds those past the window, which makes a bare "last 30 days"
 * a promise the page no longer keeps: the count beside it includes them.
 *
 * Said on the subtitle rather than only in the docs, because this line IS the
 * page's statement of what it is showing — and an operator reading "last 30
 * days" above a two-month-old muted incident would reasonably conclude the page
 * was broken.
 */
const COVERAGE_LABEL = `${LOOKBACK_LABEL} + still silenced`

/**
 * The same sentence when the server could NOT reach back 30 days.
 *
 * The list is capped at a fixed number of delivery rows as well as by the
 * window, and the cap is applied on delivery recency BEFORE incidents are
 * grouped — so a loud enough project gets a shorter window, with the oldest
 * incidents simply missing. Missing is indistinguishable from handled, which
 * makes {@link COVERAGE_LABEL} an unconditional claim the page cannot always
 * keep.
 *
 * `+ still silenced` survives the swap: the rescue that clause names runs
 * whatever the cap did, so dropping it here would trade one wrong sentence for
 * another. The truncation is stated as a REPLACEMENT for the window clause, not
 * alongside it, because "last 30 days" and "since 3 Aug" in one line are two
 * answers to the question the line exists to answer.
 */
export function coverageLabel(windowTruncatedAt: string | null): string {
  if (!windowTruncatedAt) return COVERAGE_LABEL
  return `since ${formatDateTime(windowTruncatedAt)} + still silenced`
}

/**
 * What each navigation destination is called, and the caveat its handful of
 * visible words have no room for.
 *
 * Two entries because the two pages chart different entities: announcing an
 * event-type page as "view event volume" would re-make the event/event-type
 * conflation the deny-set is fenced against. The words name the
 * CHART the reader lands on rather than the entity ("open event", "details"),
 * which is what stops the click reading as corroboration of a release-cohort
 * comparison neither page can reproduce.
 */
export const NAVIGATION_DESTINATION: Record<
  ScopeNavigationTarget['scope'],
  { words: string; title: string }
> = {
  event: {
    words: 'event volume',
    title:
      "Opens this event's own monitoring page. It charts the event's volume against the seasonal baseline over that page's own range — not the release-cohort comparison this incident made. Its By version tab holds release regressions for the current latest release only, so it will not show this comparison once a newer release ships.",
  },
  event_type: {
    words: 'event type volume',
    title:
      "Opens this event type's own monitoring page. It charts the type's aggregated volume against the seasonal baseline over that page's own range — not the release-cohort comparison this incident made. Its By version tab holds release regressions for the current latest release only, so it will not show this comparison once a newer release ships.",
  },
}

/** "Owners: Ana and Ben. Editors: Ed." for a viewer; empty until the roster answers. */
export function whoCanActLabel(owners: readonly string[], editors: readonly string[]): string {
  const parts: string[] = []
  if (owners.length > 0) parts.push(`Owners: ${joinNames(owners)}.`)
  if (editors.length > 0) parts.push(`Editors: ${joinNames(editors)}.`)
  return parts.join(' ')
}

/** One shared empty list, so a card without siblings keeps a stable prop. */
export const NO_SIBLINGS: readonly AlertInboxGroup[] = []

/** Short enough to be spoken as part of a button name, long enough to identify. */
export function scopeSummary(group: AlertInboxGroup): string {
  const names = group.scope_names.join(', ')
  if (!names) return 'this incident'
  return names.length > 60 ? `${names.slice(0, 59)}…` : names
}
