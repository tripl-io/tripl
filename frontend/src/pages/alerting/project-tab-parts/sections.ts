import type { SectionSkeletonVariant } from '@/components/states'
import { lazyWithReload } from '@/lib/lazyWithReload'

import type { InboxActionVariables } from '../AlertingInbox'
import type { InboxBulkActionRequest } from '../InboxBulkActionBar'

// One chunk per section. The page was a single ~118 KB chunk,
// and a visit only ever shows one of the four: the rule editor and replay
// behind Monitors, the incident cards behind the Inbox and the delivery rows
// behind the log load when their tab is opened. The page itself keeps the
// state they share, so switching tabs loses nothing.
const loadMonitorsSection = () => import('../MonitorsSection')
const loadDestinationsSection = () => import('../DestinationsSection')
const loadAlertingInbox = () => import('../AlertingInbox')
const loadAlertAuditPanel = () => import('../AlertAuditPanel')

export const MonitorsSection = lazyWithReload(() =>
  loadMonitorsSection().then((m) => ({ default: m.MonitorsSection })),
)
export const DestinationsSection = lazyWithReload(() =>
  loadDestinationsSection().then((m) => ({ default: m.DestinationsSection })),
)
export const AlertingInbox = lazyWithReload(() =>
  loadAlertingInbox().then((m) => ({ default: m.AlertingInbox })),
)
export const InboxBulkActionBar = lazyWithReload(() =>
  import('../InboxBulkActionBar').then((m) => ({ default: m.InboxBulkActionBar })),
)
export const AlertAuditPanel = lazyWithReload(() =>
  loadAlertAuditPanel().then((m) => ({ default: m.AlertAuditPanel })),
)

// The page does four jobs — triage incidents, tune what routes, configure the
// channels it routes to, audit delivery — and stacking them on one scroll made
// each of them harder to find.
//
// Rules used to be deliberately NOT a section here, on the reasoning that a
// rule hangs off `destination.rules` and has no existence apart from the
// destination that owns it. That was wrong in one specific way: the fourth
// section already existed, as a separate NAV ITEM called Monitors, rendering
// the same AlertRule rows under a second noun with the live state this page
// could not show. Reading a rule and editing it lived under different nav
// items, which is how the two drifted about mute. Merged later.
export const ALERTING_SECTIONS = ['inbox', 'monitors', 'destinations', 'audit'] as const
export type AlertingSection = (typeof ALERTING_SECTIONS)[number]

export const SECTION_ALIASES: Record<string, AlertingSection> = {
  rules: 'monitors',
  deliveries: 'audit',
  'delivery-log': 'audit',
}

/**
 * Each section's chunk, fetched ahead when the reader points at or focuses its
 * tab: switching tabs took 3–8s of "Loading…" in dev, and the pointer
 * is on the tab well before the click lands. `import()` is cached by the module
 * graph, so a second call costs nothing.
 */
export const SECTION_PREFETCH: Record<AlertingSection, () => Promise<unknown>> = {
  inbox: loadAlertingInbox,
  monitors: loadMonitorsSection,
  destinations: loadDestinationsSection,
  audit: loadAlertAuditPanel,
}

/** What each section's first load looks like: its own shape, not a sentence. */
export const SECTION_SKELETON: Record<AlertingSection, { variant: SectionSkeletonVariant; label: string }> = {
  inbox: { variant: 'list', label: 'Loading inbox…' },
  monitors: { variant: 'table', label: 'Loading alert rules…' },
  destinations: { variant: 'cards', label: 'Loading destinations…' },
  audit: { variant: 'table', label: 'Loading delivery log…' },
}

export const SECTION_LABELS: Record<AlertingSection, string> = {
  inbox: 'Inbox',
  // "Rules", not "Monitors": the tab, its "New rule", the "New alert
  // rule" dialog and the list's "N alert rules" named one object three ways.
  // The section KEY stays `monitors` — deep links already carry it.
  monitors: 'Rules',
  destinations: 'Destinations',
  // "Delivery log", not "Audit": the sidebar already has an "Audit log" meaning
  // something else entirely (who changed what), and this list is the messages
  // behind the Inbox's incidents. The section KEY stays `audit` — every alert
  // deep link written so far carries it.
  audit: 'Delivery log',
}

/**
 * The word a tab's count carries when the number alone says the wrong thing.
 *
 * Inbox and Delivery log both wear a red count, and a bare "Delivery log 1"
 * beside "Inbox 1" read as the same incident shown twice. It counts failed
 * deliveries — messages that never reached their destination and wait for a
 * Retry — so it says so. The Inbox count stays a bare number: open incidents
 * are what that tab lists by default.
 */
export const SECTION_COUNT_WORD: Partial<Record<AlertingSection, string>> = {
  audit: 'failed',
}

// One page of incidents. 20 was not only too small to reach 37 of 57 production
// groups — it was TIGHTER than the endpoint's own default of 50 while doing
// identical database work, because `list_alert_inbox` pulls up to 2000 rows,
// builds every response and sorts before it slices.
export const INBOX_PAGE_SIZE = 50
// One page of deliveries. Shared with AlertAuditPanel rather than duplicated
// there, so the Older step and the request that answers it cannot disagree
// about how big a page is.
export const DELIVERY_PAGE_SIZE = 50

/**
 * A bulk request once the page has attached the incidents it applies to.
 *
 * Split from `InboxBulkActionRequest` — which is what the bar raises — because
 * the bar is deliberately kept ignorant of the ids: it knows a count, the page
 * knows which rows are on screen, and only the page can prune a selection that
 * a filter change or a refetch has invalidated. Extending rather
 * than restating the bar's type keeps `mutedUntil`'s three states and their
 * documented meanings in exactly one place.
 */
export interface InboxBulkActionVariables extends InboxBulkActionRequest {
  correlationGroupIds: string[]
}

/** One card's action once the page has attached the note the card was holding. */
export interface InboxActionRequest extends InboxActionVariables {
  // Trimmed; '' when the box is empty.
  note: string
}
