import type { MetricPreviewRequest } from '@/types'
import type { MetricDraft } from './metricDraft'

/** The dry run of a SQL draft: every input its result depends on, and nothing else. */
export function sqlPreviewRequest(draft: MetricDraft): MetricPreviewRequest {
  return {
    data_source_id: draft.dataSourceId,
    sql: draft.metricSql,
    time_column: draft.sqlTimeColumn.trim(),
    value_column: draft.sqlValueColumn.trim() || null,
    interval: draft.interval,
  }
}

/**
 * Names the inputs a result belongs to. A result is shown, or trusted by Create,
 * only while the draft still has them: what changed the draft (typing, a
 * template, a refetch) does not have to remember to clear anything.
 */
export function sqlPreviewKey(request: MetricPreviewRequest): string {
  return JSON.stringify(request)
}

/** How the preview of one set of inputs ended. */
export interface SqlPreviewRun {
  inputKey: string
  /** The columns a clean run returned; null when it returned none or failed. */
  columns: string[] | null
  failed: boolean
}
