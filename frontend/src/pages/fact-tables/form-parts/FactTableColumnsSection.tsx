import { Eye, Loader2 } from 'lucide-react'
import { ColumnSuggestInput } from '@/components/column-suggest'
import { ErrorState } from '@/components/error-state'
import { examplePlaceholder } from '@/components/forms/placeholders'
import { Chip } from '@/components/primitives/chip'
import { Field, SCard } from '@/components/settings/kit'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { errorAria, type FieldErrors } from '@/lib/fieldErrors'
import type { FactTableColumn } from '@/types'
import { PREVIEW_ERROR_ID, typeTone } from './factTableFormHelpers'

interface FactTableColumnsSectionProps {
  canWrite: boolean
  columns: FactTableColumn[]
  columnsAreCurrent: boolean
  identifierColumns: string[]
  unusedSuggestions: string[]
  timestampColumn: string
  timestampSuggestions: string[]
  detectedTimestamp: string | null
  autoPreviewPending: boolean
  previewDisabled: boolean
  previewPending: boolean
  isPreviewError: boolean
  previewError: unknown
  fieldErrors: FieldErrors
  onRunPreview: () => void
  onToggleIdentifier: (columnName: string) => void
  onApplySuggestions: () => void
  onTimestampChange: (value: string) => void
}

export function FactTableColumnsSection({
  canWrite,
  columns,
  columnsAreCurrent,
  identifierColumns,
  unusedSuggestions,
  timestampColumn,
  timestampSuggestions,
  detectedTimestamp,
  autoPreviewPending,
  previewDisabled,
  previewPending,
  isPreviewError,
  previewError,
  fieldErrors,
  onRunPreview,
  onToggleIdentifier,
  onApplySuggestions,
  onTimestampChange,
}: FactTableColumnsSectionProps) {
  return (
    <SCard
      title="Columns"
      description="Detected from your query. Mark ID columns (user, order) to count them distinct. Saving reads them again if the query changed."
    >
      <div className="px-4 py-[15px] border-b border-border-subtle">
        <button
          id="fact-preview-columns"
          type="button"
          onClick={onRunPreview}
          disabled={previewDisabled}
          className="inline-flex h-8 items-center gap-[6px] rounded-control border px-3 text-body-sm font-medium transition-colors hover:bg-[var(--surface-hover)] disabled:opacity-60 border-border text-fg"
        >
          {previewPending ? (
            <Loader2 className="animate-spin" size={12} />
          ) : (
            <Eye size={12} />
          )}
          Preview columns
        </button>

        {isPreviewError && (
          <div id={PREVIEW_ERROR_ID} tabIndex={-1} className="mt-3 outline-none">
            <ErrorState compact title="Could not preview columns" error={previewError} />
          </div>
        )}

        {canWrite && !columnsAreCurrent && !previewPending && (
          <p className="mt-3 text-body-sm text-warning">
            {autoPreviewPending
              ? 'The SQL or data source changed. The columns are read again in a moment.'
              : columns.length > 0
                ? 'The SQL or data source changed since these columns were read. They refresh when you preview or save.'
                : 'No columns yet. They are read from the SQL when you preview or save.'}
          </p>
        )}

        {columns.length > 0 && (
          <div className="mt-4">
            {/* A header row says what the box marks: it is not "include
                this column", it is "count this one distinct". */}
            <div
              aria-hidden="true"
              className="mb-2 grid grid-cols-[minmax(0,1fr)_auto_72px] items-center gap-3 px-3 micro-label text-fg-tertiary"
            >
              <span>Column</span>
              <span>Type</span>
              <span
                className="text-center"
                title="Identifiers (user, session, order ids) can be counted distinct in fact metrics."
              >
                Identifier
              </span>
            </div>
            <ul className="space-y-1.5" aria-label="Fact table columns">
              {columns.map(column => (
                <li
                  key={column.name}
                  className="grid grid-cols-[minmax(0,1fr)_auto_72px] items-center gap-3 rounded-md border px-3 py-2 border-border-subtle"
                >
                  <span className="mono truncate text-body-sm text-fg">
                    {column.name}
                  </span>
                  <Chip tone={typeTone(column.type)} size="xs">
                    {column.type}
                  </Chip>
                  <span className="flex justify-center">
                    <Checkbox
                      checked={identifierColumns.includes(column.name)}
                      onCheckedChange={() => onToggleIdentifier(column.name)}
                      aria-label={`Use ${column.name} as an identifier column`}
                      title="Identifiers (user, session, order ids) can be counted distinct in fact metrics."
                    />
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {unusedSuggestions.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-body-sm text-fg-tertiary">
            <span>
              Suggested identifiers:{' '}
              <span className="mono text-fg">
                {unusedSuggestions.join(', ')}
              </span>
            </span>
            <Button type="button" variant="outline" size="xs" onClick={onApplySuggestions}>
              Use suggestions
            </Button>
          </div>
        )}
      </div>
      {/* After the preview that discovers the columns, not before it in
          the Source card, where it was free text asked too early. */}
      <Field
        label="Timestamp column"
        htmlFor="fact-timestamp"
        required
        last
        hint={
          detectedTimestamp && detectedTimestamp === timestampColumn
            ? `Detected: ${detectedTimestamp}, the query's only timestamp column. Used to bucket facts over time.`
            : 'The column used to bucket facts over time. Preview columns to pick from what the query returns.'
        }
        error={fieldErrors['fact-timestamp']}
        announceError={false}
      >
        <ColumnSuggestInput
          id="fact-timestamp"
          value={timestampColumn}
          onChange={onTimestampChange}
          suggestions={timestampSuggestions}
          placeholder={examplePlaceholder('created_at')}
          aria-required
          {...errorAria(fieldErrors, 'fact-timestamp')}
        />
      </Field>
    </SCard>
  )
}
