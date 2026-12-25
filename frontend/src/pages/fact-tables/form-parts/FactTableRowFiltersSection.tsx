import { Plus, Trash2 } from 'lucide-react'
import { examplePlaceholder } from '@/components/forms/placeholders'
import { SCard, TextInput } from '@/components/settings/kit'
import { SqlEditor } from '@/components/sql-editor'
import { errorAria, fieldErrorId, type FieldErrors } from '@/lib/fieldErrors'
import type { DbType, FactTableRowFilter } from '@/types'
import { rowFilterFieldId, type RowFilterDraft } from './factTableFormHelpers'

interface RowFilterTableSchema {
  name: string
  columns: { name: string; data_type: string }[]
}

interface FactTableRowFiltersSectionProps {
  rowFilters: RowFilterDraft[]
  dialect?: DbType
  tables: RowFilterTableSchema[]
  locked: boolean
  fieldErrors: FieldErrors
  onAdd: () => void
  onUpdate: (id: string, patch: Partial<FactTableRowFilter>) => void
  onRemove: (id: string) => void
}

export function FactTableRowFiltersSection({
  rowFilters,
  dialect,
  tables,
  locked,
  fieldErrors,
  onAdd,
  onUpdate,
  onRemove,
}: FactTableRowFiltersSectionProps) {
  return (
    <SCard
      title="Row filters"
      description="Reusable named WHERE fragments fact metrics can apply."
    >
      <div className="px-4 py-[15px]">
        {rowFilters.length === 0 ? (
          <div className="text-body-sm text-fg-tertiary">
            No row filters yet.
          </div>
        ) : (
          <>
            {/* What each input holds: once filled, nothing said which was
                the reusable name and which the condition. The
                inputs carry the same words in their names. */}
            <div
              aria-hidden="true"
              className="mb-2 hidden grid-cols-[180px_minmax(0,1fr)_32px] gap-2 micro-label sm:grid text-fg-tertiary"
            >
              <span>Name</span>
              <span>Condition (SQL WHERE)</span>
            </div>
            <ul className="space-y-3 sm:space-y-2" aria-label="Row filters">
              {rowFilters.map((filter, index) => {
                const nameId = rowFilterFieldId(filter.id, 'name')
                const sqlId = rowFilterFieldId(filter.id, 'sql')
                const rowError = fieldErrors[nameId] ?? fieldErrors[sqlId]
                return (
                  <li key={filter.id}>
                    {/* A phone gets name + remove on one line and the SQL
                        condition full width under them: side by side, the
                        condition was under 80px wide at 375px. */}
                    <div className="grid grid-cols-[minmax(0,1fr)_32px] items-start gap-2 sm:grid-cols-[180px_minmax(0,1fr)_32px]">
                      <div className="min-w-0">
                        <TextInput
                          id={nameId}
                          value={filter.name}
                          onChange={value => onUpdate(filter.id, { name: value })}
                          placeholder={examplePlaceholder('mobile_only')}
                          aria-label={`Row filter ${index + 1} name`}
                          {...errorAria(fieldErrors, nameId)}
                        />
                      </div>
                      <div className="col-span-2 row-start-2 min-w-0 sm:col-span-1 sm:col-start-2 sm:row-start-1">
                        {/* A WHERE fragment over this table: highlighted and
                            completed against its columns, with no gutter or
                            Format button per row. */}
                        <SqlEditor
                          id={sqlId}
                          ariaLabel={`Row filter ${index + 1} SQL condition`}
                          value={filter.sql}
                          onChange={value => onUpdate(filter.id, { sql: value })}
                          placeholder={examplePlaceholder("platform = 'ios'")}
                          dialect={dialect}
                          tables={tables}
                          compact
                          readOnly={locked}
                          ariaInvalid={errorAria(fieldErrors, sqlId)['aria-invalid']}
                          ariaDescribedBy={errorAria(fieldErrors, sqlId)['aria-describedby']}
                        />
                      </div>
                      <button
                        type="button"
                        onClick={() => onRemove(filter.id)}
                        aria-label={`Remove row filter ${index + 1}`}
                        className="col-start-2 row-start-1 inline-flex h-8 w-8 items-center justify-center rounded-control border transition-colors hover:bg-[var(--surface-hover)] sm:col-start-3 border-border text-fg-secondary"
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                    {rowError && (
                      <p
                        id={fieldErrorId(fieldErrors[nameId] ? nameId : sqlId)}
                        className="mt-[6px] text-body-sm leading-[1.45] text-danger"
                      >
                        {rowError}
                      </p>
                    )}
                  </li>
                )
              })}
            </ul>
          </>
        )}
        <button
          type="button"
          onClick={onAdd}
          className="mt-3 inline-flex h-8 items-center gap-[6px] rounded-control border px-3 text-body-sm font-medium transition-colors hover:bg-[var(--surface-hover)] border-border text-fg"
        >
          <Plus size={12} /> Add row filter
        </button>
      </div>
    </SCard>
  )
}
