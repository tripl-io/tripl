import type { AlertRule, MonitorStatus, ScanConfig } from '@/types'

/** A rule carrying the destination it hangs off, as the page flattens it. */
export interface RuleWithDestination extends AlertRule {
  destination_id: string
  destination_name: string
}

// One DOM for every width. The rule table used to be a fixed 840px grid
// inside a horizontal scroller, so at 768px the delete and replay icons were
// cut mid-glyph and at 390px the firing state, the switch and every action
// sat off-screen with nothing saying the table scrolled. Now:
//  - below `md` each row is a stacked card: name and state, the condition,
//    where it routes, then the switch, Edit and the "…" menu;
//  - from `md` it is the table, with "Routes to" folded into the rule cell's
//    second line until `lg` has room for its own column.
//
// The header row and each rule row are separate grids that only look like one
// table, so they must resolve the same tracks: that is why every track is
// fixed or `minmax(0, …)`, and why the action track carries a floor — the
// switch, Edit and the menu (36 + 32 + 32px and two 6px gutters) — rather
// than `auto`, which is measured per grid. Mute's durations no longer open
// inline: they live in the menu, so no row can grow wider than its
// neighbours.
//
// Every column string is written out in full: Tailwind scans source for literal
// class names, so an interpolated `grid-cols-[…]` would never be built.
const RULE_GRID_BASE = 'md:grid md:items-center md:gap-3 px-4'
const RULE_GRID_COLS
  = 'md:grid-cols-[minmax(0,2fr)_minmax(0,1.6fr)_64px_84px_minmax(112px,auto)] lg:grid-cols-[minmax(0,2fr)_minmax(0,1.6fr)_minmax(0,1fr)_64px_84px_minmax(112px,auto)]'
const RULE_GRID_COLS_READ_ONLY
  = 'md:grid-cols-[minmax(0,2fr)_minmax(0,1.6fr)_64px_84px_minmax(72px,auto)] lg:grid-cols-[minmax(0,2fr)_minmax(0,1.6fr)_minmax(0,1fr)_64px_84px_minmax(72px,auto)]'

/** The one grid definition the header row and every rule row must share. */
export function ruleGridClass(canWrite: boolean): string {
  return `${RULE_GRID_BASE} ${canWrite ? RULE_GRID_COLS : RULE_GRID_COLS_READ_ONLY}`
}

/** How long a just-created rule stays highlighted in the list. */
export const NEW_RULE_HIGHLIGHT_MS = 1500

/** The stat tiles that filter the rules table, by the state each one counts. */
export const STATE_FILTER_LABEL: Record<MonitorStatus, string> = {
  firing: 'Firing',
  warning: 'Warning',
  healthy: 'Healthy',
}

/**
 * The scan a rule is bound to, as the settings row names it.
 *
 * Three states, not two: while the scan list is still loading the name is not
 * known YET, and printing "unknown scan" then was indistinguishable from the
 * scan having been deleted.
 */
export function scanSettingLabel(
  scanConfigId: string | null,
  scans: ScanConfig[],
  scansLoaded: boolean,
  scansFailed: boolean,
): string {
  if (!scanConfigId) return 'all scans'
  const name = scans.find(scan => scan.id === scanConfigId)?.name
  if (name !== undefined) return name
  if (scansLoaded) return 'unknown scan'
  // A failed list will not answer on its own; "…" would read as loading forever.
  return scansFailed ? 'scan unavailable' : '…'
}
