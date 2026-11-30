import { Field, NativeSelect } from '@/components/settings/kit'
import type { DataSource } from '@/types'
import { pickedTable, tableBaseQuery } from './scanTableQuery'

/**
 * Source, then table, then preview: the shortest way to a first read. Picking a
 * table writes `SELECT * FROM <table>` as the base query, so the SQL editor
 * underneath stays the one place the query lives. Once the query is hand
 * written the picker steps aside instead of overwriting it.
 */
export function ScanTablePicker({
  tables,
  dialect,
  baseQuery,
  onBaseQueryChange,
}: {
  tables: readonly { name: string }[] | undefined
  dialect?: DataSource['db_type']
  baseQuery: string
  onBaseQueryChange: (query: string) => void
}) {
  const names = tables?.map(table => table.name) ?? []
  const current = pickedTable(baseQuery, names, dialect)
  if (!names.length || current === null) return null
  return (
    <Field
      label="Table"
      htmlFor="scan-table"
      hint="Pick the table your events land in. tripl writes the base query for you; edit it below for anything more."
    >
      <NativeSelect
        id="scan-table"
        width="fill"
        value={current}
        onChange={value => onBaseQueryChange(value ? tableBaseQuery(value, dialect) : '')}
        options={[
          { value: '', label: 'Select…' },
          ...names.map(name => ({ value: name, label: name })),
        ]}
      />
    </Field>
  )
}
