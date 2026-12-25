import type { useQueryClient } from '@tanstack/react-query'
import { metricsCatalogKey } from '@/lib/queryKeys'
import type {
  MetricCreate,
  MetricDefinitionDetailResponse,
  MetricDefinitionListResponse,
  MetricDefinitionUpdate,
} from '@/types'
import type { SavedSqlQuery } from '../SqlDefinitionFields'

/** What a save sends, fixed when it is asked for: the confirm it waits on names this. */
export type SaveRequest = { create: MetricCreate } | { update: MetricDefinitionUpdate }

/** Units offered as one-click chips beside the Unit input. */
export const UNIT_SUGGESTIONS = ['%', 'ms', '$', 'users'] as const

/** Why a draft or archived metric shows no data: said under Status. */
export const STATUS_HINT =
  'Only active metrics are collected on schedule and monitored. Draft and archived metrics are not.'

/** What the history-loss confirm and the inline notice both say. */
export const DEFINITION_CHANGE_MESSAGE =
  'This changes what the metric measures. Saving deletes its collected values, breakdowns and anomalies, and collection starts over from scratch.'

/**
 * The saved SQL query of an existing SQL metric, for "Compare with saved".
 * Null for a new metric or any other kind: there is nothing saved to compare.
 */
export function savedSqlQueryOf(metric: MetricDefinitionDetailResponse | null): SavedSqlQuery | null {
  if (!metric || metric.kind !== 'sql') return null
  const config = metric.config
  const valueColumn = typeof config.value_column === 'string' && config.value_column ? config.value_column : null
  return {
    dataSourceId: metric.data_source_id,
    sql: typeof config.metric_sql === 'string' ? config.metric_sql : '',
    timeColumn: typeof config.time_column === 'string' ? config.time_column : '',
    valueColumn,
  }
}

/** Every catalog row cached for `slug`, across the filtered pages. */
export function cachedCatalogItems(
  qc: ReturnType<typeof useQueryClient>,
  slug: string,
): MetricDefinitionListResponse['items'] {
  return qc
    .getQueriesData<MetricDefinitionListResponse>({ queryKey: metricsCatalogKey(slug) })
    .flatMap(([, data]) => (data && Array.isArray(data.items) ? data.items : []))
}
