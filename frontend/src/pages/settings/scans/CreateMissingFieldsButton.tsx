import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { fieldsApi } from '@/api/fields'
import type { EventType, ScanConfigPreview } from '@/types'
import { Button } from '@/components/ui/button'
import { ErrorState } from '@/components/error-state'
import { DashedNote } from '@/components/primitives/dashed-note'
import { isJsonPreviewType } from './scanUtils'
import { projectEventTypesKey } from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { useActiveBranchId } from '@/hooks/useBranch'
import { countOf, pluralize } from '@/lib/plural'

/**
 * Declares the columns a run would skip as fields on the scan's event type.
 *
 * The list is the DRY RUN's `unmapped_columns` — never a second computation.
 * This component used to derive "which columns have no field" itself, excluding
 * only the event type column and the time column, while the preview panel
 * rendered directly above it derived the same idea from the backend's full
 * `reserved_catalog_columns` set (app version, platform, event-group-rule and
 * name-format columns too). Two answers to one question, one above the other, on
 * the same screen: the panel listed `app_version` as reserved — "tripl already
 * uses these, so they never become event fields" — while this button offered to
 * create a field for it, which `plan_column_meta` would then fold into event
 * identity on every subsequent run.
 *
 * So there is no local reserved set here any more. The answer is computed once,
 * by the backend, from the draft the dry run actually ran on; this component
 * turns it into an action. It renders only while that answer is current — a
 * stale answer names columns for the event type the user has since changed away
 * from, and creating fields on the wrong event type is not recoverable from this
 * form.
 *
 * The fields always go to MAIN, whatever branch is selected: scans read and
 * write the main plan, and `eventType` is main's, so a branch id would name an
 * event type that branch does not have. On a branch the copy says so, since the
 * new fields will not show up in the plan the reader is looking at.
 */
export function CreateMissingFieldsButton({
  slug,
  eventType,
  preview,
  unmappedColumns,
  onCreated,
}: {
  slug: string
  eventType: EventType | undefined
  preview: ScanConfigPreview | null
  /** `ScanDryRunResponse['unmapped_columns']` — the one source of truth. */
  unmappedColumns: string[]
  /** Called once the fields exist, so the caller can re-ask what is still unmapped. */
  onCreated?: () => void
}) {
  const qc = useQueryClient()
  const where = useActiveBranchId() === null ? '' : ' in the main plan'
  // Every name created while this dry run's answer is on screen, not only the
  // latest batch: a second create while the re-check is still running must not
  // bring the first batch back onto the offer.
  const [created, setCreated] = useState<ReadonlySet<string>>(() => new Set())
  const mutation = useMutation({
    // Rendered inline below.
    meta: SILENT_ERROR_META,
    mutationFn: (fields: { name: string; display_name: string; field_type: string }[]) =>
      fieldsApi.bulkCreate(slug, eventType!.id, fields, null),
    onSuccess: (_result, fields) => {
      setCreated(previous => new Set([...previous, ...fields.map(field => field.name)]))
      onCreated?.()
      return qc.invalidateQueries({ queryKey: projectEventTypesKey(slug) })
    },
  })

  if (!eventType || !preview) return null

  // The list is the answer the dry run gave BEFORE the fields existed, and it
  // stays on screen until the re-check lands. Offering the same columns again
  // is how one click became duplicate fields or a conflict, so what
  // was just created is taken off the offer straight away.
  const remaining = unmappedColumns.filter(column => !created.has(column))

  const createdNote = created.size > 0 && (
    <p role="status" className="text-body-sm text-success">
      Created {countOf(created.size, 'field', 'fields')} on "{eventType.display_name}"{where}.
    </p>
  )

  if (remaining.length === 0) return createdNote || null

  // The panel above has already said these columns are skipped, so this block is
  // only the offer to stop skipping them. `json` vs `string` is the entire type
  // inference a scan performs; a column the sample rows did not describe falls
  // back to `string`, which is what a scan would store it as anyway.
  const typeOf = (column: string) => {
    const previewColumn = preview.columns.find(candidate => candidate.name === column)
    return previewColumn && isJsonPreviewType(previewColumn.type_name) ? 'json' : 'string'
  }

  return (
    <div className="space-y-2">
      {createdNote}
      <DashedNote className="flex items-center justify-between gap-3">
        <p className="text-body-sm text-fg-tertiary">
          Add {pluralize(remaining.length, 'it', 'them')} to
          {' '}"{eventType.display_name}"{where} and runs will collect {pluralize(remaining.length, 'it', 'them')} instead.
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={mutation.isPending}
          onClick={() =>
            mutation.mutate(
              remaining.map(column => ({
                name: column,
                display_name: column,
                field_type: typeOf(column),
              })),
            )
          }
        >
          {mutation.isPending ? 'Creating…' : `Create ${countOf(remaining.length, 'field', 'fields')}`}
        </Button>
      </DashedNote>
      {mutation.isError && (
        <ErrorState compact title="Could not create the fields" error={mutation.error} />
      )}
    </div>
  )
}
