import type { ComponentType, CSSProperties } from 'react'
import {
  Activity,
  Bell,
  FileText,
  Gauge,
  Layers,
  Link2,
  List,
  Table2,
  Tag,
  Variable,
} from 'lucide-react'
import type { SearchEntityType, SearchResult } from '@/types'

export const SEARCH_TYPE_META: Record<
  SearchEntityType,
  {
    heading: string
    icon: ComponentType<{ className?: string; style?: CSSProperties }>
  }
> = {
  event: { heading: 'Events', icon: Tag },
  event_type: { heading: 'Event types', icon: Layers },
  field: { heading: 'Fields', icon: List },
  meta_field: { heading: 'Meta fields', icon: FileText },
  variable: { heading: 'Properties', icon: Variable },
  relation: { heading: 'Relations', icon: Link2 },
  tag: { heading: 'Tags', icon: Tag },
  metric: { heading: 'Metrics', icon: Gauge },
  fact_table: { heading: 'Fact tables', icon: Table2 },
  scan_config: { heading: 'Scans', icon: Activity },
  alert_rule: { heading: 'Alert rules', icon: Bell },
  doc: { heading: 'Docs', icon: FileText },
}

/**
 * Buckets the ranked result list by entity type, preserving the server's order.
 *
 * A `Map` keyed on first appearance is doing load-bearing work here, not just
 * grouping: the groups come out in the order their best result arrived, and each
 * group's rows stay in the order the API sent them. That is the ordering the
 * palette now renders verbatim, so a `sort` added anywhere in this
 * function would undo the fix without touching the component.
 *
 * It does NOT fully preserve rank ACROSS groups: for [event 0.99, variable 0.98,
 * event 0.10] the weak event still lands above the strong variable, because its
 * group opened first. That is a known limitation of showing typed headings at
 * all, and it is a separate decision from the client re-scoring this commit
 * removes.
 */
export function groupSearchResults(results: SearchResult[]) {
  const groups = new Map<SearchEntityType, SearchResult[]>()
  for (const result of results) {
    const items = groups.get(result.entity_type) ?? []
    items.push(result)
    groups.set(result.entity_type, items)
  }
  return Array.from(groups.entries())
}

export type PaletteIcon = ComponentType<{
  className?: string
  style?: CSSProperties
}>

declare const paletteValueBrand: unique symbol
/**
 * cmdk's identity for one row — namespaced, and branded so it cannot be typed by
 * hand at a call site.
 *
 * `Item`'s `value` used to be `${label} ${hint} ${keywords}`: a string built to
 * be FUZZY-SCORED, back when cmdk's own filter ran. With that filter off
 * the string has exactly one job left — cmdk marks a row selected by
 * comparing its `value` against the list's current value — and two rows carrying
 * one string are BOTH announced as `aria-selected`. Two rows do collide once the
 * keyword stuffing is gone: the static Event types row is label=display_name,
 * hint=name, and the server's own event_type document is title=display_name,
 * subtitle=name (backend/src/tripl/services/search/search_documents.py:339-343) — the
 * same two strings in the same order. Searching for an event type you can also
 * see in the static list is not an exotic case, it is the common one.
 *
 * The brand is why this is a compile error rather than a comment: every value has
 * to come from `paletteValue`, so a new row cannot be added without picking a
 * namespace, and no namespace can be reached from another one's inputs.
 */
export type PaletteValue = string & { readonly [paletteValueBrand]: true }

export const paletteValue = {
  nav: (path: string) => `nav:${path}` as PaletteValue,
  project: (projectId: string) => `project:${projectId}` as PaletteValue,
  eventType: (eventTypeId: string) => `event-type:${eventTypeId}` as PaletteValue,
  search: (documentId: string) => `search:${documentId}` as PaletteValue,
  variants: (groupKey: string) => `variants:${groupKey}` as PaletteValue,
  account: (action: string) => `account:${action}` as PaletteValue,
  action: (action: string) => `action:${action}` as PaletteValue,
  branch: (branchId: string) => `branch:${branchId}` as PaletteValue,
  ai: () => 'ai:ask' as PaletteValue,
}

/** One static row, as data, so its group can decide whether it survives typing. */
export interface PaletteRow {
  value: PaletteValue
  label: string
  hint?: string
  /**
   * Other words a row answers to, matched by word prefix (not shown). The old
   * name of a renamed page ("Schema & fields"), or what a settings section
   * holds ("timezone" for General) (#238).
   */
  keywords?: readonly string[]
  icon: PaletteIcon
  iconColor?: string
  active?: boolean
  onSelect: () => void
}

/** A heading and the rows under it, before or after narrowing. */
export interface PaletteGroup {
  heading: string
  rows: PaletteRow[]
}

/**
 * Does a static row survive what has been typed so far?
 *
 * cmdk used to answer this, and taking the job off it is the whole point:
 * its `shouldFilter` prop covers filtering and SORTING together, so leaving it on
 * to keep the static groups responsive also let it re-append every knowledge
 * result in its own fuzzy-score order (cmdk 1.1.1 `dist/index.mjs` sorts by
 * commandScore, then `appendChild`s each node) — throwing away the relevance
 * ranking the backend spent #113, #114 and a migration computing.
 *
 * Substring rather than a fuzzy score, deliberately. Nothing static is RANKED: a
 * group shows a row or it does not, and the rows inside it stay in the order they
 * are written in. A score here would reintroduce the reordering in miniature.
 *
 * An empty query matches everything, which is what makes a freshly opened palette
 * show the full menu.
 */
export function matchesQuery(
  query: string,
  haystack: (string | undefined | null)[],
  keywords: readonly string[] = [],
): boolean {
  const needle = query.trim().toLowerCase()
  if (!needle) return true
  // Every word must land somewhere, in any order: "fact table" missed while
  // "revenue" found the Orders fact table, because the phrase was matched
  // whole (#238). Keywords match by word prefix only, so a one-letter
  // query does not light up every row with that letter inside a keyword.
  const keywordWords = keywords.flatMap(keyword => keyword.toLowerCase().split(/\s+/))
  return needle.split(/\s+/).every(
    token =>
      haystack.some(term => term?.toLowerCase().includes(token))
      || keywordWords.some(word => word.startsWith(token)),
  )
}

/**
 * Narrows each group against the query and drops the ones left with no rows.
 *
 * The narrowing has to happen HERE, in the caller, rather than inside a group
 * component that hides itself: the list-wide "No matches." line has to know
 * whether any static row survived at all, and a component that decides its own
 * visibility can only report that to the DOM. Deriving the survivors up front is
 * what lets the empty state be computed once instead of being guessed twice —
 * "No matches." and "No knowledge matches." used to render on the same
 * keystroke because each was answering a different question.
 *
 * Dropping the whole group and not just its rows is load-bearing on cmdk 1.1.1:
 * with `shouldFilter={false}` a `Command.Group`'s `hidden` computation
 * short-circuits to visible, so a group whose every child returned `null` would
 * keep its heading standing over nothing.
 */
export function visibleStaticGroups(query: string, groups: PaletteGroup[]): PaletteGroup[] {
  return groups
    .map(group => ({
      heading: group.heading,
      rows: group.rows.filter(row => matchesQuery(query, [row.label, row.hint], row.keywords)),
    }))
    .filter(group => group.rows.length > 0)
}

/**
 * What the knowledge section of the list is showing right now — exactly one of
 * these, ever.
 *
 * `error` exists because it used to be indistinguishable from `empty`: a failed
 * request left `searchQuery.data?.items ?? []` at zero length and the palette
 * announced "No knowledge matches.", i.e. told the user their knowledge base
 * held nothing when in fact the request never completed.
 *
 * `off` is the only state in which the list-wide empty line may render, which is
 * what makes the two empty states mutually exclusive by construction.
 */
export type KnowledgeState = 'off' | 'searching' | 'error' | 'empty' | 'results'

/**
 * How far the previous query's rows are dimmed while the next search runs. Far
 * enough to read as "not the answer yet", not so far that they stop being
 * legible — they are still the rows Enter will act on.
 */
export const STALE_RESULT_OPACITY = 0.55

/**
 * Words people type for a project page that its label does not contain: the
 * names pages had before a rename, and the object nouns other screens use.
 */
export const NAV_KEYWORDS: Record<string, string[]> = {
  // The sidebar's main pages under their names before they were Home,
  // Alerts and Scans: the words people learned still find them.
  overview: ['overview', 'live activity', 'dashboard', 'kpi'],
  schema: ['schema & fields', 'schema', 'custom properties'],
  // The destinations by name too: a PagerDuty or Slack destination is set up
  // on this page in every edition, so "pagerduty" must not find only the
  // Enterprise escalation settings.
  alerting: ['alerting', 'monitors', 'alert rules', 'incidents', 'inbox', 'destinations', 'slack', 'telegram', 'teams', 'pagerduty', 'webhook'],
  anomalies: ['signals', 'spikes', 'drops', 'detection settings', 'sensitivity', 'threshold'],
  metrics: ['fact tables', 'kpi'],
  scans: ['data', 'warehouse', 'sql', 'freshness'],
  branches: ['review', 'merge', 'merge policy', 'plan rules', 'approvals'],
  history: ['snapshots', 'revisions'],
  duplicates: ['merge', 'near-duplicates', 'naming', 'successor'],
  // The app says undocumented and missing events; the old names, which the
  // API and the CLI still use, stay findable.
  reconciliation: ['undocumented events', 'missing events', 'shadow events', 'dead events', 'unplanned events'],
  events: ['tracking plan', 'catalog'],
  docs: ['notes', 'wiki', 'markdown', 'catalog', 'skills', 'agents'],
}

/**
 * Settings rows whose rail label collides with a project page in the same
 * list: the project's Audit log (More › Admin) is filtered to the project, the
 * organization's is not. The settings palette lists no project pages, so it
 * keeps the rail label.
 */
export const SETTINGS_LABEL: Record<string, string> = {
  'inst-audit': 'Organization audit log',
}

/**
 * Is `next` the search that produced `held`, one keystroke on?
 *
 * Either direction, because both typing and backspacing refine: "check" holds
 * while "checko" is in flight, and "checkout" holds while "checkou" is. An empty
 * `held` means this palette session has never had rows, so there is nothing it
 * is entitled to keep.
 */
export function isSearchRefinement(held: string, next: string): boolean {
  if (!held) return false
  return held.startsWith(next) || next.startsWith(held)
}
