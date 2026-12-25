import type { ChipTone } from '@/components/primitives/chip'
import type { SelectOption } from '@/components/settings/kit'
import { NAME_MAX_LENGTH, tooLong } from '@/lib/identifier'
import type {
  FactTableColumn,
  FactTableCreate,
  FactTablePreviewResponse,
  FactTableRowFilter,
  FactTableUpdate,
} from '@/types'

/** The inline "Could not preview columns" block; a failed save-time preview focuses it. */
export const PREVIEW_ERROR_ID = 'fact-preview-error'

export function toOptions(prefix: string, items: { value: string; label: string }[]): SelectOption[] {
  return [{ value: '', label: prefix }, ...items]
}

// Bucket a raw warehouse type string into a coarse family for the badge tone.
// The badge text always shows the raw type; the tone is purely a visual cue.
export function typeTone(raw: string): ChipTone {
  const t = raw.toLowerCase()
  if (/(int|numeric|decimal|float|double|real|number|serial)/.test(t)) return 'accent'
  if (/(timestamp|date|time)/.test(t)) return 'info'
  if (/(bool)/.test(t)) return 'success'
  return 'neutral'
}

// A row-filter entry with a stable client-side id. The editable list keys by
// this id rather than the array index, so removing a middle row no longer
// reuses a DOM node and jumps focus/cursor to the wrong row. The id is stripped
// before building the create/update payload (the API expects only name + sql).
export interface RowFilterDraft extends FactTableRowFilter {
  id: string
}

/**
 * The first row-filter name that appears twice, or `null`.
 *
 * A fact metric stores the NAME of the filter it applies, and the collector
 * resolves it to the FIRST stored filter with that name, so a repeat makes one
 * of the two SQL fragments permanently unreachable while both keep showing up in
 * the metric form's picker. The backend refuses such a payload outright
 * (`schemas/fact_table._reject_duplicate_filter_names`); this is only the
 * affordance that says so before a filled-in form round-trips to a 422.
 *
 * Fed the `cleanRowFilters()` output rather than the drafts so it judges exactly
 * what the request will carry — names trimmed, incomplete rows already dropped —
 * and cannot disagree with the validator it is mirroring. Returning the first
 * repeat rather than a count is what lets the message name the offending filter,
 * which matters because a fact table whose STORED filters already collide (the
 * backend validates input only, and never backfilled) will now fail a save the
 * user did not break.
 */
export function firstRepeatedFilterName(filters: FactTableRowFilter[]): string | null {
  const seen = new Set<string>()
  for (const filter of filters) {
    if (seen.has(filter.name)) return filter.name
    seen.add(filter.name)
  }
  return null
}

/**
 * The columns are what this source + SQL returned, and the identifiers and the
 * timestamp are picked among them: a save sends all of them or none.
 */
export const QUERY_FIELDS = [
  'data_source_id',
  'sql',
  'columns',
  'identifier_columns',
  'timestamp_column',
] as const satisfies readonly (keyof FactTableUpdate)[]

/** What a save sends, fixed once its columns are known to match its SQL. */
export type SaveRequest = { create: FactTableCreate } | { update: FactTableUpdate }

/** What a column preview introspects: the source and the SQL. */
export interface PreviewRequest {
  dataSourceId: string
  sql: string
  timestampColumn: string
}

/** The columns a save persists, with the identifier picks made on them. */
export interface Introspection {
  columns: FactTableColumn[]
  identifierColumns: string[]
}

/**
 * Identity of the input a column list was introspected from. The columns are
 * only true for the source + SQL they came from; any change to either makes
 * them a guess.
 */
export function introspectionKey(dataSourceId: string, sql: string): string {
  return JSON.stringify([dataSourceId, sql.trim()])
}

/**
 * Re-derive the identifier selection from fresh suggestions while preserving
 * the user's manual picks relative to the previous suggestion set: columns the
 * user checked beyond the old suggestions stay checked (if they still exist),
 * columns the user unchecked in this session stay unchecked. On the first
 * preview of an edit session the previous suggestion set is empty, so every
 * saved `identifier_column` counts as a manual pick and is UNION-ed with the
 * new candidates — a preview may ADD newly-suggested columns but never
 * silently DROPS a saved pick.
 */
export function mergeIdentifierPicks(
  current: readonly string[],
  previousCandidates: readonly string[],
  res: FactTablePreviewResponse,
): string[] {
  const existingNames = new Set(res.columns.map(column => column.name))
  const manuallyAdded = current.filter(
    name => !previousCandidates.includes(name) && existingNames.has(name),
  )
  const manuallyRemoved = new Set(previousCandidates.filter(name => !current.includes(name)))
  const next = res.identifier_candidates.filter(name => !manuallyRemoved.has(name))
  return [...next, ...manuallyAdded.filter(name => !next.includes(name))]
}

/** The message for a timestamp column the introspected SQL does not return. */
export function timestampColumnError(timestampColumn: string, columns: FactTableColumn[]): string | null {
  const wanted = timestampColumn.trim()
  if (!wanted || columns.length === 0) return null
  if (columns.some(column => column.name === wanted)) return null
  return `"${wanted}" is not a column of this SQL. Pick one of the previewed columns.`
}

export const rowFilterFieldId = (filterId: string, part: 'name' | 'sql') =>
  `fact-row-filter-${filterId}-${part}`

export function cleanRowFilters(rowFilters: RowFilterDraft[]): FactTableRowFilter[] {
  return rowFilters
    .map(f => ({ name: f.name.trim(), sql: f.sql.trim() }))
    .filter(f => f.name && f.sql)
}

interface ValidateFactTableInput {
  isNew: boolean
  displayName: string
  name: string
  dataSourceId: string
  sql: string
  timestampColumn: string
  columns: FactTableColumn[]
  columnsAreCurrent: boolean
  rowFilters: RowFilterDraft[]
}

/** Field id → message, in the order the fields appear on the page. */
export function validateFactTable({
  isNew,
  displayName,
  name,
  dataSourceId,
  sql,
  timestampColumn,
  columns,
  columnsAreCurrent,
  rowFilters,
}: ValidateFactTableInput): Record<string, string> {
  const errs: Record<string, string> = {}
  if (!displayName.trim()) errs['fact-display-name'] = 'Display name is required.'
  else if (tooLong(displayName, NAME_MAX_LENGTH)) {
    errs['fact-display-name'] = `Display name must be at most ${NAME_MAX_LENGTH} characters.`
  }
  if (isNew && !name.trim()) errs['fact-name'] = 'Internal name is required.'
  else if (isNew && tooLong(name, NAME_MAX_LENGTH)) {
    errs['fact-name'] = `Internal name must be at most ${NAME_MAX_LENGTH} characters.`
  }
  if (!dataSourceId) errs['fact-data-source'] = 'A data source is required.'
  if (!sql.trim()) errs['fact-sql'] = 'The fact table SQL is required.'
  if (!timestampColumn.trim()) {
    errs['fact-timestamp'] = 'A timestamp column is required.'
  } else if (columnsAreCurrent) {
    const mismatch = timestampColumnError(timestampColumn, columns)
    if (mismatch) errs['fact-timestamp'] = mismatch
  }
  // A half-filled row used to be dropped on save without a word, so a metric
  // naming that filter lost it. Only an entirely blank row is dropped.
  rowFilters.forEach((filter, index) => {
    const hasName = !!filter.name.trim()
    const hasSql = !!filter.sql.trim()
    if (hasName !== hasSql) {
      errs[rowFilterFieldId(filter.id, hasName ? 'sql' : 'name')] =
        `Row filter ${index + 1} needs both a name and a SQL condition — complete it or remove it.`
    }
  })
  const repeated = firstRepeatedFilterName(cleanRowFilters(rowFilters))
  if (repeated !== null) {
    const second = rowFilters.filter(filter => filter.name.trim() === repeated)[1]
    if (second) {
      errs[rowFilterFieldId(second.id, 'name')] =
        `Two row filters are named "${repeated}". Metrics reference a filter by name, ` +
        'so each name can only be used once.'
    }
  }
  return errs
}
