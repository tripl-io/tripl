import type { ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { DialogFooter } from '@/components/ui/dialog'
import { useDialogLeave } from '@/components/ui/dialog-guard'

/**
 * The footer of a form dialog: Cancel (outline) on the left of the primary
 * action, which is on the right. Labels follow the glossary: the opening
 * button says "New X", this submit says "Create X" (create) or "Save" (edit).
 *
 * `submitLabel` defaults to "Save"; pass "Create rule" for a create dialog.
 * While `pending` the submit shows `pendingLabel` ("Saving…") and both buttons
 * are disabled (Escape and an overlay click still close the dialog). Submits its form (type="submit"); pass `formId` when the
 * footer sits outside the `<form>` element. A destructive confirm belongs to
 * ConfirmDialog, not here.
 */
export function DialogFormFooter({
  onCancel,
  submitLabel = 'Save',
  pendingLabel = 'Saving…',
  cancelLabel = 'Cancel',
  pending = false,
  submitDisabled = false,
  formId,
  onSubmit,
  leading,
  wrapSubmit,
  className,
}: {
  onCancel: () => void
  submitLabel?: string
  pendingLabel?: string
  cancelLabel?: string
  pending?: boolean
  submitDisabled?: boolean
  formId?: string
  /** For a footer outside a form: runs instead of a native submit. */
  onSubmit?: () => void
  /** Extra content on the left (secondary buttons, a status line). Stretches below sm; style a status line yourself. */
  leading?: ReactNode
  /** Wraps the submit button (a demo coach mark, say). */
  wrapSubmit?: (submit: ReactNode) => ReactNode
  className?: string
}) {
  // Cancel asks first when the enclosing Dialog holds unsaved input.
  const leave = useDialogLeave()
  const submit = (
    <Button
      type={onSubmit ? 'button' : 'submit'}
      form={formId}
      onClick={onSubmit}
      disabled={pending || submitDisabled}
    >
      {pending ? pendingLabel : submitLabel}
    </Button>
  )
  return (
    <DialogFooter className={className}>
      {leading && <div className="flex min-w-0 flex-1 flex-col gap-2 text-body-sm sm:flex-row sm:flex-wrap sm:items-center">{leading}</div>}
      <Button type="button" variant="outline" onClick={() => leave(onCancel)} disabled={pending}>
        {cancelLabel}
      </Button>
      {wrapSubmit ? wrapSubmit(submit) : submit}
    </DialogFooter>
  )
}
