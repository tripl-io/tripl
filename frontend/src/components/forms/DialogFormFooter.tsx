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
  /** Extra content on the left (a status line, a secondary link). A button here sets its own
   * text colour, since the wrapper is tertiary text. On phones it stretches like the others. */
  leading?: ReactNode
  className?: string
}) {
  // Cancel asks first when the enclosing <Dialog dirty> holds unsaved input.
  const leave = useDialogLeave()
  return (
    <DialogFooter className={className}>
      {leading && <div className="min-w-0 text-body-sm text-fg-tertiary max-sm:flex max-sm:[&>button]:w-full sm:flex-1 sm:self-center">{leading}</div>}
      <Button type="button" variant="outline" onClick={() => leave(onCancel)} disabled={pending}>
        {cancelLabel}
      </Button>
      <Button
        type={onSubmit ? 'button' : 'submit'}
        form={formId}
        onClick={onSubmit}
        disabled={pending || submitDisabled}
      >
        {pending ? pendingLabel : submitLabel}
      </Button>
    </DialogFooter>
  )
}
