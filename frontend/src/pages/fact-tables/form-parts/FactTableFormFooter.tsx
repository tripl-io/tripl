import { Loader2, Plus, Save, Trash2 } from 'lucide-react'
import { UsedBySection } from '@/components/dependencies/UsedBySection'
import { ErrorState } from '@/components/error-state'
import { SaveBar } from '@/components/forms/SaveBar'
import { attentionSummary } from '@/components/forms/validation'
import { Button } from '@/components/ui/button'
import { focusField } from '@/lib/fieldErrors'

interface FactTableFormFooterProps {
  slug: string
  factTableId: string | null
  canWrite: boolean
  isNew: boolean
  errorEntries: [string, string][]
  isSaveError: boolean
  saveError: unknown
  busy: boolean
  saving: boolean
  onDelete: () => void
  onClose: () => void
}

export function FactTableFormFooter({
  slug,
  factTableId,
  canWrite,
  isNew,
  errorEntries,
  isSaveError,
  saveError,
  busy,
  saving,
  onDelete,
  onClose,
}: FactTableFormFooterProps) {
  return (
    <>
      {errorEntries.length > 0 && (
        <div
          role="alert"
          className="mb-[18px] rounded-card border px-4 py-3 text-body-sm bg-danger-soft text-danger"
          style={{
            borderColor: 'color-mix(in oklab, var(--danger) 35%, var(--border))',
          }}
        >
          <ul className="list-disc space-y-1 pl-4">
            {errorEntries.map(([key, error]) => (
              <li key={key}>
                <button
                  type="button"
                  onClick={() => focusField(key)}
                  className="text-left underline decoration-transparent underline-offset-2 hover:decoration-current focus-visible:decoration-current"
                >
                  {error}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* The metrics that read this table (#257) — the same set the server
          refuses a delete or a breaking edit over. Fact tables are
          project-level, so main's graph. */}
      {factTableId && (
        <UsedBySection
          className="mb-[18px]"
          slug={slug}
          entity={{ kind: 'fact_table', id: factTableId }}
          branchId={null}
        />
      )}

      {isSaveError && (
        <div className="mb-[18px]">
          <ErrorState compact title="Could not save fact table" error={saveError} />
        </div>
      )}

      {/* Sticky, so Save and the reason it is blocked stay on screen on a
          long form. The status jumps to the first flagged field. */}
      <SaveBar
        status={attentionSummary(errorEntries.length)}
        statusTone="danger"
        onStatusClick={errorEntries[0] ? () => focusField(errorEntries[0]![0]) : undefined}
      >
        {canWrite && factTableId && (
          // Bare red, as destructive actions on a detail page are.
          <Button
            type="button"
            variant="danger"
            onClick={onDelete}
            disabled={busy}
          >
            <Trash2 aria-hidden="true" />
            Delete fact table
          </Button>
        )}
        <Button type="button" variant={canWrite ? 'ghost' : 'outline'} onClick={onClose}>
          {canWrite ? 'Cancel' : 'Close'}
        </Button>
        {canWrite && (
          <Button type="submit" disabled={busy}>
            {saving ? (
              <Loader2 className="animate-spin" aria-hidden="true" />
            ) : isNew ? (
              <Plus aria-hidden="true" />
            ) : (
              <Save aria-hidden="true" />
            )}
            {isNew ? 'Create fact table' : 'Save fact table'}
          </Button>
        )}
      </SaveBar>
    </>
  )
}
