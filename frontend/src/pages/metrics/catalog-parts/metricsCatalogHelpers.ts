import { createContext } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { metricsCatalogApi } from '@/api/metricsCatalog'
import type { ChipTone } from '@/components/primitives/chip'
import { factOperandConfigToPayload, readFactOperandConfig } from '@/lib/factOperandConfig'
import { metricDefinitionKey, metricsCatalogKey } from '@/lib/queryKeys'
import {
  METRIC_STATUS_LABEL,
  METRIC_STATUSES,
  type EventCompositionMetricCreate,
  type FactMetricCreate,
  type MetricCreate,
  type MetricDefinitionDetailResponse,
  type MetricDefinitionListItem,
  type MetricDefinitionListResponse,
  type MetricKind,
  type MetricScanInterval,
  type MetricStatus,
  type SqlMetricCreate,
} from '@/types'
import { listCatalogPage, type CatalogListParams } from '../catalogRequests'

// The metric name gets the widest flexible track on purpose. Its cell packs a
// dot, a truncating name and a nowrap kind chip, so the widest chip ("Event
// composition", ~109px) left only ~125px for a name needing ~127px at 1.3fr —
// "Purchase conversion" clipped to save two characters while Latest held
// "10.95 %" (~55px of glyphs) in ~200px. 2fr:1fr moves ~50px to the
// name; Latest still fits its widest realistic value ("1,234,567 sessions").
export const METRIC_GRID =
  'grid grid-cols-[18px_20px_minmax(0,2fr)_minmax(0,1fr)_104px_84px_84px_28px] items-center gap-3 px-4'
  // Tablet (md-lg): the Updated column goes, or the grid ran 22px wider than
  // its card and clipped the row menus at 768.
  + ' max-lg:grid-cols-[18px_20px_minmax(0,2fr)_minmax(0,1fr)_104px_84px_28px]'
  // Below md each row is a two-line card instead of a 748px-wide strip the
  // phone scrolls sideways through: handle, checkbox, name and menu on top,
  // the latest value and status under the name. The trend sparkline and the
  // relative "updated" time are the columns a phone does without.
  + ' max-md:grid-cols-[18px_20px_minmax(0,1fr)_auto_28px] max-md:gap-y-1'

/**
 * A viewer can neither reorder, select nor act on a row, so their grid has no
 * handle, checkbox or menu tracks: those left an empty 44px gutter.
 */
export const VIEWER_GRID =
  'grid grid-cols-[minmax(0,2fr)_minmax(0,1fr)_104px_84px_84px] items-center gap-3 px-4'
  + ' max-lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_104px_84px]'
  + ' max-md:grid-cols-[minmax(0,1fr)_auto] max-md:gap-y-1'

/** Where each cell sits in the phone card; no effect from md up. */
export const PHONE_CELL = {
  grip: 'max-md:col-start-1 max-md:row-start-1',
  select: 'max-md:col-start-2 max-md:row-start-1',
  name: 'max-md:col-span-2 max-md:col-start-3 max-md:row-start-1',
  latest: 'max-md:col-start-3 max-md:row-start-2',
  status: 'max-md:col-start-4 max-md:row-start-2',
  menu: 'max-md:col-start-5 max-md:row-start-1',
  dropped: 'max-md:hidden',
} as const

/** {@link PHONE_CELL} for the viewer grid, which starts at the name. */
export const VIEWER_PHONE_CELL = {
  ...PHONE_CELL,
  name: 'max-md:col-span-2 max-md:col-start-1 max-md:row-start-1',
  latest: 'max-md:col-start-1 max-md:row-start-2',
  status: 'max-md:col-start-2 max-md:row-start-2',
} as const

/** The Updated column: dropped on tablets as well as phones. */
export const UPDATED_CELL = 'max-lg:hidden'

/**
 * The kind chip in a row: short, so it stops eating the name at tablet width.
 * The full label rides in its title.
 */
export const KIND_CHIP_LABEL: Record<MetricKind, string> = {
  fact: 'Fact',
  sql: 'SQL',
  event_composition: 'Events',
}

export const STATUS_TONE: Record<MetricStatus, ChipTone> = {
  draft: 'neutral',
  active: 'success',
  archived: 'warning',
}

// The filter chips' options. "Not filtering" is the chip's own `any`,
// which Radix Select needs because it cannot carry the URL's empty value.
export const ANY_FILTER = 'any'
export const KIND_FILTER_OPTIONS: { value: MetricKind; label: string }[] = [
  { value: 'fact', label: 'Fact' },
  { value: 'sql', label: 'SQL' },
  { value: 'event_composition', label: 'Event composition' },
]
export const STATUS_FILTER_OPTIONS = METRIC_STATUSES.map(status => ({
  value: status,
  label: METRIC_STATUS_LABEL[status],
}))
export type ReviewFilter = 'reviewed' | 'unreviewed'
export const REVIEW_FILTER_OPTIONS: { value: ReviewFilter; label: string }[] = [
  { value: 'reviewed', label: 'Reviewed' },
  { value: 'unreviewed', label: 'Not reviewed' },
]

// Interval → milliseconds, for the staleness threshold.
const INTERVAL_MS: Record<MetricScanInterval, number> = {
  '15m': 15 * 60_000,
  '1h': 60 * 60_000,
  '6h': 6 * 60 * 60_000,
  '1d': 24 * 60 * 60_000,
  '1w': 7 * 24 * 60 * 60_000,
}

// A metric is "stale" once its freshest bucket is older than this many
// intervals — long enough that a scheduled collection was almost certainly
// missed, not merely running a little late.
const STALE_INTERVAL_MULTIPLIER = 3

export type SignalFilter = 'anomalies' | 'stale'
export const SIGNAL_FILTERS: readonly SignalFilter[] = ['anomalies', 'stale']

/** The URL search params the catalog's filters live in. */
export type FilterParam = 'q' | 'status' | 'kind' | 'review' | 'signal' | 'fact_table'

/** How long the search box waits after the last keystroke before writing `q`. */
export const SEARCH_URL_WRITE_MS = 250

/** How long an archive/restore toast (and its Undo) stays up. */
export const ARCHIVE_TOAST_MS = 10_000

// The list endpoint caps a page at 1000 rows (backend metrics_catalog.py).
const CATALOG_PAGE_SIZE = 1000
// A catalog this many pages deep is not a real project; stop rather than loop
// against a server whose `total` keeps moving.
const MAX_CATALOG_PAGES = 20

/**
 * The whole filtered catalog, page after page. The screen renders, counts,
 * selects and reorders "the catalog", so a single default page (200 rows) left
 * everything past it invisible while the header still said "250 total", and a
 * drag sent a partial `metric_ids` list. If the server's total still
 * outruns what arrived (rows added mid-walk, or the page cap), the caller sees
 * `items.length < total` and says so instead of pretending.
 */
export async function fetchWholeCatalog(
  slug: string,
  params: Omit<CatalogListParams, 'offset' | 'limit'>,
): Promise<MetricDefinitionListResponse> {
  const first = await listCatalogPage(slug, { ...params, offset: 0, limit: CATALOG_PAGE_SIZE })
  let items = first.items
  for (let page = 1; page < MAX_CATALOG_PAGES && items.length < first.total; page += 1) {
    const next = await listCatalogPage(slug, {
      ...params,
      offset: items.length,
      limit: CATALOG_PAGE_SIZE,
    })
    if (next.items.length === 0) break
    items = [...items, ...next.items]
  }
  return { ...first, items }
}

// A latest-scan signal (state !== 'recent') is an active anomaly on the most
// recent scan; a 'recent' signal means the newest scan was already clean.
// Mirrors the per-row `isActiveSignal` check in MetricRow.
export function hasActiveSignal(metric: MetricDefinitionListItem): boolean {
  return !!metric.latest_signal && metric.latest_signal.state !== 'recent'
}

// Staleness path: MetricDefinitionListItem DOES carry a
// last-bucket timestamp (`latest_bucket`) alongside the collection `interval`,
// so we compute real staleness rather than fabricating a signal or falling back
// to a Draft count. Only ACTIVE metrics can be stale — drafts never started
// collecting and archived metrics were stopped on purpose — and only when the
// freshest bucket is older than STALE_INTERVAL_MULTIPLIER × the interval. A
// metric with no bucket or no interval is treated as not-yet-collecting.
export function isStaleMetric(metric: MetricDefinitionListItem, now: number): boolean {
  if (metric.status !== 'active') return false
  if (!metric.latest_bucket || !metric.interval) return false
  const intervalMs = INTERVAL_MS[metric.interval]
  if (!intervalMs) return false
  const bucketTs = Date.parse(metric.latest_bucket)
  if (Number.isNaN(bucketTs)) return false
  return now - bucketTs > STALE_INTERVAL_MULTIPLIER * intervalMs
}

// Name clashes the duplicate retries through before giving up.
export const MAX_COPY_NAME_ATTEMPTS = 5

/**
 * Map a loaded metric definition to a fresh create payload for "Duplicate as
 * draft": copy presentation + kind-specific collection config verbatim for all
 * three kinds, overriding identity (display/internal name), forcing
 * `status: 'draft'`, appending it to the end (`order: 0`) and clearing review. The response nests kind config under `config`; the create
 * union expects it at the shapes MetricForm builds, so each kind is
 * remapped explicitly.
 */
export function buildDuplicatePayload(
  def: MetricDefinitionDetailResponse,
  displayName: string,
  name: string,
): MetricCreate {
  const config = def.config
  const strOrNull = (key: string): string | null =>
    typeof config[key] === 'string' ? (config[key] as string) : null
  const base = {
    anomaly_detection_enabled: def.anomaly_detection_enabled,
    app_version_column: def.app_version_column,
    breakdown_columns: def.breakdown_columns,
    breakdown_values_limit: def.breakdown_values_limit,
    color: def.color,
    description: def.description,
    display_name: displayName,
    name,
    // 0 appends the copy to the end of the catalog; the source's own order
    // made the backend keep it, so the two tied for one position.
    order: 0,
    owner_id: def.owner_id,
    platform_column: def.platform_column,
    // A fresh draft has not been reviewed, whatever its source was.
    reviewed: false,
    status: 'draft' as const,
    unit: def.unit,
  }

  if (def.kind === 'sql') {
    const payload: SqlMetricCreate = {
      ...base,
      kind: 'sql',
      interval: def.interval ?? '1h',
      data_source_id: def.data_source_id ?? '',
      config: {
        metric_sql: typeof config['metric_sql'] === 'string' ? (config['metric_sql'] as string) : '',
        time_column: typeof config['time_column'] === 'string' ? (config['time_column'] as string) : '',
        value_column: strOrNull('value_column'),
      },
      replay_chunk_interval: def.replay_chunk_interval,
    }
    return payload
  }

  if (def.kind === 'fact') {
    if (def.composition === 'ratio') {
      const payload: FactMetricCreate = {
        ...base,
        kind: 'fact',
        composition: 'ratio',
        interval: def.interval ?? '1h',
        numerator: factOperandConfigToPayload(readFactOperandConfig(config['numerator'])),
        denominator: factOperandConfigToPayload(readFactOperandConfig(config['denominator'])),
        replay_chunk_interval: def.replay_chunk_interval,
      }
      return payload
    }
    const payload: FactMetricCreate = {
      ...base,
      kind: 'fact',
      composition: 'single',
      interval: def.interval ?? '1h',
      // One narrowing reader for every stored operand: it validates
      // the aggregation, filters `row_filters` to strings and folds a legacy
      // single `row_filter` in, which this copy used to lose.
      ...factOperandConfigToPayload(
        readFactOperandConfig(config, {
          factTableId: def.fact_table_id,
          aggregation: def.aggregation,
        }),
      ),
      fact_table_id: def.fact_table_id,
      replay_chunk_interval: def.replay_chunk_interval,
    }
    return payload
  }

  const payload: EventCompositionMetricCreate = {
    ...base,
    kind: 'event_composition',
    composition: def.composition ?? 'single',
    numerator_event_id: def.numerator_event_id,
    numerator_event_type_id: def.numerator_event_type_id,
    denominator_event_id: def.denominator_event_id,
    denominator_event_type_id: def.denominator_event_type_id,
    user_id_column: strOrNull('user_id_column'),
  }
  return payload
}

/**
 * What a catalog write or a settled collect makes stale: every catalog list in
 * the project, and the definitions the editor and the drilldown read. Without
 * the latter, Edit right after Archive opened on the old status.
 */
export function catalogKeys(slug: string | undefined) {
  return [metricsCatalogKey(slug), metricDefinitionKey(slug)] as const
}

export function invalidateCatalog(
  qc: QueryClient,
  slug: string | undefined,
  keys: ReturnType<typeof catalogKeys> = catalogKeys(slug),
): void {
  for (const queryKey of keys) void qc.invalidateQueries({ queryKey })
}

/**
 * The catalog's clock, read only by the "5m ago" texts, so the minute tick
 * repaints those and not every row around them.
 */
export const CatalogNowContext = createContext(0)

/**
 * Put metrics back to the statuses they had before a status change — the
 * Undo on the success toast. One bulk call per previous status.
 */
export async function restoreStatuses(
  slug: string,
  previous: ReadonlyArray<{ id: string; status: MetricStatus }>,
): Promise<void> {
  const byStatus = new Map<MetricStatus, string[]>()
  for (const { id, status } of previous) {
    byStatus.set(status, [...(byStatus.get(status) ?? []), id])
  }
  for (const [status, metricIds] of byStatus) {
    await metricsCatalogApi.bulkUpdate(slug, { metric_ids: metricIds, status })
  }
}
