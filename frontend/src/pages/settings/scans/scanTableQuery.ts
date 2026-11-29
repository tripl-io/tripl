import type { DataSource } from '@/types'

/** Dialects that quote identifiers with backticks; the rest use double quotes. */
const BACKTICK_DIALECTS = new Set<string>(['clickhouse', 'bigquery', 'databricks'])

/** A name part the warehouse reads unquoted: one case, letters, digits, underscores. */
const PLAIN_PART = /^(?:[a-z_][a-z0-9_]*|[A-Z_][A-Z0-9_]*)$/

function quotePart(part: string, quote: string): string {
  if (PLAIN_PART.test(part)) return part
  return `${quote}${part.split(quote).join(quote + quote)}${quote}`
}

/**
 * The base query a picked table stands for. Each part of a schema-qualified
 * name is quoted only when the warehouse would not read it as written (mixed
 * case, a hyphen, a space), so plain names stay readable.
 */
export function tableBaseQuery(table: string, dialect?: DataSource['db_type']): string {
  const quote = dialect && BACKTICK_DIALECTS.has(dialect) ? '`' : '"'
  return `SELECT * FROM ${table.split('.').map(part => quotePart(part, quote)).join('.')}`
}

/**
 * The table a base query reads, when the query is exactly what picking one of
 * `tables` wrote; '' for an empty query, null for a query someone wrote by hand.
 */
export function pickedTable(
  baseQuery: string,
  tables: readonly string[],
  dialect?: DataSource['db_type'],
): string | null {
  const trimmed = baseQuery.trim()
  if (!trimmed) return ''
  return tables.find(table => tableBaseQuery(table, dialect) === trimmed) ?? null
}
