import { NoProjectDataSource } from '@/components/data-sources/no-project-data-source'
import { sqlPlaceholder } from '@/components/forms/placeholders'
import { Field, NativeSelect, SCard, type SelectOption } from '@/components/settings/kit'
import { SqlEditor } from '@/components/sql-editor'
import { errorAria, fieldErrorId, type FieldErrors } from '@/lib/fieldErrors'
import type { DbType } from '@/types'

interface FactTableQuerySectionProps {
  noDataSources: boolean
  dataSourceId: string
  dataSourceOptions: SelectOption[]
  sql: string
  dialect?: DbType
  tables?: Parameters<typeof SqlEditor>[0]['tables']
  locked: boolean
  fieldErrors: FieldErrors
  onDataSourceChange: (value: string) => void
  onSqlChange: (value: string) => void
}

export function FactTableQuerySection({
  noDataSources,
  dataSourceId,
  dataSourceOptions,
  sql,
  dialect,
  tables,
  locked,
  fieldErrors,
  onDataSourceChange,
  onSqlChange,
}: FactTableQuerySectionProps) {
  return (
    <SCard title="Data source and query" description="Where the query runs and what it reads. A read-only SELECT (WITH … SELECT works too).">
      <Field
        label="Data source"
        htmlFor={noDataSources ? false : 'fact-data-source'}
        errorId={fieldErrorId('fact-data-source')}
        required
        error={fieldErrors['fact-data-source']}
        announceError={false}
      >
        {noDataSources ? (
          <NoProjectDataSource id="fact-data-source" />
        ) : (
          <NativeSelect
            id="fact-data-source"
            value={dataSourceId}
            onChange={onDataSourceChange}
            options={dataSourceOptions}
            aria-required
            {...errorAria(fieldErrors, 'fact-data-source')}
          />
        )}
      </Field>
      <Field
        label="SQL"
        htmlFor="fact-sql"
        required
        stacked
        last
        error={fieldErrors['fact-sql']}
        announceError={false}
      >
        <SqlEditor
          id="fact-sql"
          ariaLabel="Fact table SQL"
          value={sql}
          onChange={onSqlChange}
          // Visibly a comment, never a query already in the editor.
          placeholder={sqlPlaceholder('A read-only SELECT over one table or view, e.g.', 'SELECT id, user_id, amount, created_at FROM orders')}
          dialect={dialect}
          tables={tables}
          minHeight="160px"
          // A long query scrolls inside the editor; uncapped it grew the form
          // to thousands of pixels.
          maxHeight="360px"
          readOnly={locked}
          ariaRequired
          ariaInvalid={errorAria(fieldErrors, 'fact-sql')['aria-invalid']}
          ariaDescribedBy={errorAria(fieldErrors, 'fact-sql')['aria-describedby']}
        />
      </Field>
    </SCard>
  )
}
