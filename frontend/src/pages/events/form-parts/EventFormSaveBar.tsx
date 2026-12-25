import type { ReactNode, RefObject } from 'react'
import { CheckCircle2, Copy, Loader2, Plus, Save } from 'lucide-react'
import { SaveBar } from '@/components/forms/SaveBar'
import { focusFirstInvalid, missingSummary } from '@/components/forms/validation'
import { Button } from '@/components/ui/button'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import type { EventReplacement } from './useEventFormChecks'

export interface EventFormSaveBarProps {
  formRef: RefObject<HTMLFormElement | null>
  isNew: boolean
  canWrite: boolean
  editable: boolean
  cannotSave: boolean
  isPending: boolean
  lockedReason?: ReactNode
  lockedAction?: ReactNode
  invalidJsonFieldLabels: readonly string[]
  invalidNumberFieldLabels: readonly string[]
  submitted: boolean
  missingLabels: readonly string[]
  justCreated: string | null
  replaces: EventReplacement | null
  activeBranchName: string | undefined
  onClose: () => void
  onDuplicate?: () => void
  onSaveAndAddAnother: () => void
}

export function EventFormSaveBar({
  formRef,
  isNew,
  canWrite,
  editable,
  cannotSave,
  isPending,
  lockedReason,
  lockedAction,
  invalidJsonFieldLabels,
  invalidNumberFieldLabels,
  submitted,
  missingLabels,
  justCreated,
  replaces,
  activeBranchName,
  onClose,
  onDuplicate,
  onSaveAndAddAnother,
}: EventFormSaveBarProps) {
  const blockingFieldLabels = [...invalidJsonFieldLabels, ...invalidNumberFieldLabels]
  // One line beside Save, in red because every reason here blocks it.
  // A JSON or number field can sit far above the fold, so the reason a
  // disabled Save is disabled belongs next to the button, not only beside the
  // field.
  const blockingSummary =
    blockingFieldLabels.length > 0 ? (
      <>
        {invalidJsonFieldLabels.length > 0 && <>Fix the JSON in: {invalidJsonFieldLabels.join(', ')}</>}
        {invalidJsonFieldLabels.length > 0 && invalidNumberFieldLabels.length > 0 && '. '}
        {invalidNumberFieldLabels.length > 0 && (
          <>Enter a number or a property in: {invalidNumberFieldLabels.join(', ')}</>
        )}
      </>
    ) : submitted ? (
      missingSummary(missingLabels)
    ) : null

  return (
    /* The sticky action row: Save stays on screen however long the
       form, with the one line that says why it is blocked, or what the
       last "Save and add another" created. */
    <SaveBar
      status={
        lockedReason ??
        blockingSummary ??
        (justCreated !== null ? (
          // Success-toned, with a check: a grey line was easy to
          // miss, and missing it is how a second press happened.
          <span className="inline-flex items-start gap-1.5">
            <CheckCircle2 className="mt-[3px] size-3.5 shrink-0" aria-hidden="true" />
            <span>
              Created {justCreated}. The values below are still the ones it was made
              from — change what differs and save the next one.
            </span>
          </span>
        ) : isNew && editable && replaces ? (
          // The one side effect of this save that is not the event itself,
          // named beside the button that causes it.
          <span data-testid="replaces-confirm">
            Creating this event also deprecates{' '}
            <span className="font-medium">{replaces.name}</span>, with this event as its
            successor.
          </span>
        ) : isNew && activeBranchName ? (
          // Where this lands, beside the button that lands it.
          <>
            Adds to branch <span className="font-medium">{activeBranchName}</span>; it
            reaches main when the branch is merged.
          </>
        ) : null)
      }
      statusTone={
        lockedReason
          ? 'warning'
          : blockingSummary
            ? 'danger'
            : justCreated !== null
              ? 'success'
              : isNew && editable && replaces
                ? 'warning'
                : 'muted'
      }
      onStatusClick={
        blockingSummary
          ? () => {
              if (formRef.current) focusFirstInvalid(formRef.current)
            }
          : undefined
      }
    >
      <Button type="button" variant="ghost" onClick={onClose}>
        {editable ? 'Cancel' : 'Close'}
      </Button>
      {canWrite && lockedAction}
      {editable && !isNew && onDuplicate && (
        // type="button": the form's submit is Save. No requestLeave here —
        // it is a navigation, so the router blocker asks once on its own.
        <Button type="button" variant="ghost" onClick={onDuplicate}>
          <Copy aria-hidden="true" />
          Duplicate
        </Button>
      )}
      {editable && isNew && (
        <Button
          type="button"
          variant="outline"
          onClick={onSaveAndAddAnother}
          disabled={cannotSave}
        >
          {isPending
            ? <Loader2 className="animate-spin" aria-hidden="true" />
            : <Plus aria-hidden="true" />}
          Save and add another
        </Button>
      )}
      {editable && (
        <ScenarioCoachMark step="edit-event/save" when={!isNew}>
          <Button type="submit" disabled={cannotSave}>
            {isPending
              ? <Loader2 className="animate-spin" aria-hidden="true" />
              : isNew ? <Plus aria-hidden="true" /> : <Save aria-hidden="true" />}
            {isNew ? 'Create event' : 'Save event'}
          </Button>
        </ScenarioCoachMark>
      )}
    </SaveBar>
  )
}
