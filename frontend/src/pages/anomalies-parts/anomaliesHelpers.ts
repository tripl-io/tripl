import {
  DEFAULT_MAGNITUDE_LEVEL,
  MAGNITUDE_PRESETS,
  type MagnitudeLevel,
} from '@/lib/signalMagnitude'
import { VERDICT_OPTIONS, needsVerdict } from '@/lib/signalVerdict'
import type { MonitoringSignal, SignalVerdictKind } from '@/types'

// Change sits right after the scope and its trend, the one figure a reader
// scans for. The trend column is sm+ only: its cell is `hidden` below,
// which takes it out of the phone card's grid altogether.
// Below `sm` the same four cells fold into a two-line card — scope and change on
// the first line, values and time on the second — instead of a 640px table in a
// sideways scroller that hid "how bad" and "how recent" off-screen.
// The last column is the row's action menu. On a phone it spans both
// lines of the two-line card, so the other cells keep their two columns.
export const ANOMALY_GRID =
  'grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-0.5 px-4 sm:grid-cols-[minmax(0,1.7fr)_80px_112px_minmax(0,1fr)_120px_28px]'

// ───────── Magnitude filter ─────────
//
// The presets, the threshold and relativeEffect() live in @/lib/signalMagnitude
// so this page, the Overview headline, the top-bar bell and the backend badge
// all rank and gate signals identically — they drifted apart twice when each
// surface kept its own copy.

/** The demo steps that send the visitor into an incident from this list. */
export type AnomalyCoachStep = 'explore/visit-anomaly' | 'find-what-broke/open-mismatch'

// The four scopes that have a monitoring detail route (metric scope_ref is the
// metric definition id, routed via getMetricMonitoringPath); getMonitoringPath
// throws for the rest, so non-linkable signals render as a plain (unlinked) row.
export function isLinkableScope(signal: MonitoringSignal): boolean {
  return (
    signal.scope_type === 'project_total'
    || signal.scope_type === 'event_type'
    || signal.scope_type === 'event'
    || signal.scope_type === 'metric'
  )
}

/** Scan id → scan name, for the facet below. Unrelated to scope naming. */
export type ScanNames = ReadonlyMap<string, string>

export const ALL_SCANS = 'all'
// Catalog-metric signals belong to no scan: MetricDefinition series are
// project-global, so their scan_config_id is NULL. They still need a home in a
// facet keyed by scan, or they become unreachable the moment a scan is picked —
// and, less kindly, a raw `null` used as a Map key made the label expression
// call .slice on it and white-screen the whole page.
export const CATALOG_METRICS = 'catalog-metrics'
export const facetKey = (scanConfigId: string | null | undefined): string =>
  scanConfigId ?? CATALOG_METRICS
export const facetLabel = (id: string, scanNames: ScanNames): string =>
  id === CATALOG_METRICS ? 'Catalog metrics' : (scanNames.get(id) ?? `Scan ${id.slice(0, 8)}`)

// ───────── Verdict filter (#254) ─────────
//
// The page opens on the signals nobody has answered yet: "Needs verdict" is
// the default, absent from the URL like every other default; `?verdict=all`
// clears it and `?verdict=<kind>` lists one verdict. Filtered here, on the one
// shared expanded list, rather than with the server's `?needs_verdict=true`:
// the bell and Overview read the same cache entry, and a second key would fork
// it.
export type VerdictFilter = 'needs' | 'all' | SignalVerdictKind
export const DEFAULT_VERDICT_FILTER: VerdictFilter = 'needs'
const VERDICT_FILTERS: readonly VerdictFilter[] = [
  'needs',
  'all',
  ...VERDICT_OPTIONS.map((option) => option.verdict),
]
export const toVerdictFilter = (value: string | null): VerdictFilter =>
  VERDICT_FILTERS.find((filter) => filter === value) ?? DEFAULT_VERDICT_FILTER

export function matchesVerdictFilter(signal: MonitoringSignal, filter: VerdictFilter): boolean {
  if (filter === 'all') return true
  if (filter === 'needs') return needsVerdict(signal)
  return signal.verdict?.verdict === filter
}

/** `?level=` → a preset, degrading an absent or unknown value to the default. */
export const toMagnitudeLevel = (value: string | null): MagnitudeLevel =>
  MAGNITUDE_PRESETS.find((preset) => preset.id === value)?.id ?? DEFAULT_MAGNITUDE_LEVEL
