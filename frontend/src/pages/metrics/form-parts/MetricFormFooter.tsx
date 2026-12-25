import { Loader2, Plus, Save } from 'lucide-react'
import { ErrorState } from '@/components/error-state'
import { SaveBar } from '@/components/forms/SaveBar'
import { attentionSummary } from '@/components/forms/validation'
import { Button } from '@/components/ui/button'

interface MetricFormFooterProps {
  canWrite: boolean
  isNew: boolean
  errorEntries: [string, string][]
  saveError: unknown
  isSaveError: boolean
  isSavePending: boolean
  saveBlocked: boolean
  onGoToField: (key: string) => void
  onClose: () => void
  onSaveDraft: () => void
}

export function MetricFormFooter({
  canWrite,
  isNew,
  errorEntries,
  saveError,
  isSaveError,
  isSavePending,
  saveBlocked,
  onGoToField,
  onClose,
  onSaveDraft,
}: MetricFormFooterProps) {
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
          {/* Each message is a link to its field: a keyboard or screen-reader
              user lands on the control instead of hunting for it. */}
          <ul className="list-disc space-y-1 pl-4">
            {errorEntries.map(([key, error]) => (
              <li key={key}>
                <button
                  type="button"
                  onClick={() => onGoToField(key)}
                  className="text-left underline decoration-transparent underline-offset-2 hover:decoration-current focus-visible:decoration-current"
                >
                  {error}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {isSaveError && (
        <div className="mb-[18px]">
          <ErrorState compact title="Could not save metric" error={saveError} />
        </div>
      )}

      {/* Sticky, so Save and the reason it is blocked stay on screen on a
          2,500-3,600px form. The status jumps to the first field.
          A new metric is created collecting, or parked as a draft: the old
          Draft default was never collected and nothing said so. */}
      <SaveBar
        status={
          attentionSummary(errorEntries.length)
          ?? (isNew && canWrite ? 'Drafts are saved but not collected or monitored.' : null)
        }
        statusTone={errorEntries.length > 0 ? 'danger' : 'muted'}
        onStatusClick={errorEntries[0] ? () => onGoToField(errorEntries[0]![0]) : undefined}
      >
        <Button type="button" variant={canWrite ? 'ghost' : 'outline'} onClick={onClose}>
          {canWrite ? 'Cancel' : 'Close'}
        </Button>
        {canWrite && isNew && (
          <Button
            type="button"
            variant="outline"
            disabled={isSavePending || saveBlocked}
            onClick={onSaveDraft}
          >
            Save as draft
          </Button>
        )}
        {canWrite && (
          <Button type="submit" disabled={isSavePending || saveBlocked}>
            {isSavePending ? (
              <Loader2 className="animate-spin" aria-hidden="true" />
            ) : isNew ? (
              <Plus aria-hidden="true" />
            ) : (
              <Save aria-hidden="true" />
            )}
            {isNew ? 'Create metric' : 'Save metric'}
          </Button>
        )}
      </SaveBar>
    </>
  )
}
