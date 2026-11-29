import { Field, NativeSelect } from '@/components/settings/kit'
import { pickedTable, tableBaseQuery } from './scanTableQuery'

/**
 * Source, then table, then preview: the shortest way to a first read. Picking a
 * table writes `SELECT * FROM <table>` as the base query, so the SQL editor
 * underneath stays the one place the query lives. Once the query is hand
 * written the picker steps aside instead of overwriting it.
 */
export function ScanTablePicker({
  tables,
  baseQuery,
  onBaseQueryChange,
}: {
  tables: readonly { name: string }[] | undefined
  baseQuery: string
  onBaseQueryChange: (query: string) => void
}) {
  const current = pickedTable(baseQuery)
  if (!tables?.length || current === null) return null
  return (
    <Field
      label="Table"
      htmlFor="scan-table"
      hint="Pick the table your events land in. tripl writes the base query for you; edit it below for anything more."
    >
      <NativeSelect
        id="scan-table"
        width="fill"
        value={tables.some(table => table.name === current) ? current : ''}
        onChange={value => onBaseQueryChange(value ? tableBaseQuery(value) : '')}
        options={[
          { value: '', label: 'Select…' },
          ...tables.map(table => ({ value: table.name, label: table.name })),
        ]}
      />
    </Field>
  )
}
