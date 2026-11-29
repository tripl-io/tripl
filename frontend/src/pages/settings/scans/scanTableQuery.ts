/** The base query a picked table stands for. */
export function tableBaseQuery(table: string): string {
  return `SELECT * FROM ${table}`
}

/**
 * The table a base query reads, when the query is exactly what picking that
 * table wrote; '' for an empty query, null for a query someone wrote by hand.
 */
export function pickedTable(baseQuery: string): string | null {
  const trimmed = baseQuery.trim()
  if (!trimmed) return ''
  const match = /^SELECT \* FROM (\S+)$/i.exec(trimmed)
  return match?.[1] ?? null
}
