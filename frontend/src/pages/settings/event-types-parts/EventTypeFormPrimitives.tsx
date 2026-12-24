import { useId, type CSSProperties, type ReactNode } from 'react'
import { Field, NativeSelect } from '@/components/settings/kit'
import { useFieldControlId } from '@/components/settings/field-control-id'
import { Button } from '@/components/ui/button'
import { TableCell, TableHead, TableRow } from '@/components/ui/table'
import { Textarea } from '@/components/ui/textarea'
import { DEFAULT_ENTITY_COLOR } from '@/types'
import { cn } from '@/lib/utils'
import { TEXT_INPUT_CLASS } from '@/pages/events/eventFormLayout'
import { describedByIds, SFieldHintContext, useSFieldHintId } from '../sFieldContext'

// ─────────────────── Shared page-style UI primitives ───────────────────
// Composed from design tokens; exported for EventTypeDetailView to reuse so the
// settings surface stays visually consistent without a separate shared module.
// Section cards are the kit `Panel`: the local `SCard` copy is gone.

export function ColorPicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  // Takes the enclosing SField's label when there is one.
  const id = useFieldControlId()
  return (
    <div className="flex items-center gap-2.5">
      <input
        id={id}
        type="color"
        value={value || DEFAULT_ENTITY_COLOR}
        onChange={(e) => onChange(e.target.value)}
        aria-label="Color"
        className="cursor-pointer rounded-control p-0.5"
        style={{ width: 40, height: 34, border: '1px solid var(--border)', background: 'none' }}
      />
      <span className="mono text-body-sm text-fg-secondary">
        {value || DEFAULT_ENTITY_COLOR}
      </span>
    </div>
  )
}

/**
 * The Cancel / submit pair of a short event-type form, for a `Panel`'s
 * `footer` slot (which draws the sunken bar around it).
 */
export function SaveFooter({
  onCancel,
  pending,
  disabled,
  status,
  submitLabel = 'Save',
}: {
  onCancel?: () => void
  pending?: boolean
  /** Nothing to save yet (e.g. the form is unchanged). */
  disabled?: boolean
  /** A short outcome line beside the button, such as "Saved". */
  status?: string
  submitLabel?: string
}) {
  return (
    <>
      <span role="status" className="mr-auto text-body-sm text-fg-tertiary">
        {status}
      </span>
      {onCancel && (
        <Button type="button" variant="outline" size="sm" onClick={onCancel}>
          Cancel
        </Button>
      )}
      <Button type="submit" size="sm" disabled={pending || disabled}>
        {submitLabel}
      </Button>
    </>
  )
}

/**
 * A labelled row of the event-type forms.
 *
 * The caption is a real `<label>` pointing at the row's control, and the hint
 * describes it. Both used to be plain text beside it, so every input here was
 * announced as an unlabeled "edit text" and clicking a label focused nothing.
 * The id travels the way the settings kit's `Field` sends it: the
 * S* controls below (and ColorPicker) claim it through `useFieldControlId`, and
 * a row holding any other control passes `htmlFor` naming that control's id,
 * or `false` for a row with no single control, which is then named as a group.
 */
export function SField({
  label,
  hint,
  last,
  htmlFor,
  required,
  optional,
  children,
}: {
  label: string
  hint?: string
  last?: boolean
  htmlFor?: string | false
  /** The kit's required mark beside the label; the control sets its own `aria-required`. */
  required?: boolean
  /** The kit's quiet "Optional" tag beside the caption. */
  optional?: boolean
  children: ReactNode
}) {
  const hintId = useId()
  // The kit Field row: one implementation of the caption, the label
  // association, the phone stacking and the required / error wiring. This only
  // keeps the event-type forms' narrower caption column, and hands the hint's
  // id to the S* controls so they are described by it.
  return (
    <Field
      label={label}
      hint={hint ? <span id={hintId}>{hint}</span> : undefined}
      last={last}
      htmlFor={htmlFor}
      required={required}
      optional={optional}
      labelWidth={180}
    >
      <SFieldHintContext.Provider value={hint ? hintId : undefined}>{children}</SFieldHintContext.Provider>
    </Field>
  )
}

export function SInput({
  value,
  onChange,
  mono,
  placeholder,
  disabled,
  ariaLabel,
  invalid,
  describedBy,
  inputMode,
  id,
  required,
}: {
  value: string
  onChange: (v: string) => void
  mono?: boolean
  placeholder?: string
  disabled?: boolean
  ariaLabel?: string
  invalid?: boolean
  describedBy?: string
  inputMode?: React.HTMLAttributes<HTMLInputElement>['inputMode']
  id?: string
  required?: boolean
}) {
  const controlId = useFieldControlId(id)
  const hintId = useSFieldHintId()
  return (
    // The event form's control: its edge, focus accent, faint
    // placeholder and 16px-on-phones text, so a type's settings and an
    // event's fields read as one form.
    <input
      id={controlId}
      className={cn(TEXT_INPUT_CLASS, 'max-w-[420px]', mono && 'mono')}
      value={value}
      placeholder={placeholder}
      disabled={disabled}
      inputMode={inputMode}
      aria-required={required || undefined}
      aria-label={ariaLabel}
      aria-invalid={invalid || undefined}
      aria-describedby={describedByIds(describedBy, hintId)}
      onChange={(e) => onChange(e.target.value)}
    />
  )
}

/** A two-row textarea that takes its SField's label and hint. */
export function STextarea({
  value,
  onChange,
}: {
  value: string
  onChange: (v: string) => void
}) {
  const controlId = useFieldControlId()
  const hintId = useSFieldHintId()
  return (
    <Textarea
      id={controlId}
      value={value}
      rows={2}
      aria-describedby={hintId}
      onChange={(e) => onChange(e.target.value)}
    />
  )
}

export function SSelect({
  value,
  onChange,
  options,
  id,
  ariaLabel,
}: {
  value: string
  onChange: (v: string) => void
  options: { value: string; label: string }[]
  id?: string
  ariaLabel?: string
}) {
  const hintId = useSFieldHintId()
  // The kit's select, capped at the text inputs' 420px so the column
  // keeps one right edge.
  return (
    <div className="max-w-[420px]">
      <NativeSelect
        id={id}
        width="fill"
        value={value}
        aria-label={ariaLabel}
        aria-describedby={hintId}
        onChange={onChange}
        options={options}
      />
    </div>
  )
}

// The shared table's cells, in this page's denser type. `wideOnly` hides a
// low-value column below `md`, header and cells alike.
export function Th({
  children,
  align,
  style,
  className: extra,
  wideOnly,
}: {
  children?: ReactNode
  align?: 'right'
  className?: string
  style?: CSSProperties
  wideOnly?: boolean
}) {
  return (
    <TableHead
      scope="col"
      className={cn(
        'h-8 px-3.5 micro-label',
        align === 'right' && 'text-right',
        wideOnly && 'hidden md:table-cell',
        extra,
      )}
      style={{ color: 'var(--fg-subtle)', ...style }}
    >
      {children}
    </TableHead>
  )
}

export function Td({
  children,
  align,
  className,
  wideOnly,
}: {
  children?: ReactNode
  align?: 'right'
  className?: string
  wideOnly?: boolean
}) {
  return (
    <TableCell
      className={cn(
        'px-3.5 text-body-sm',
        align === 'right' && 'text-right',
        wideOnly && 'hidden md:table-cell',
        className,
      )}
    >
      {children}
    </TableCell>
  )
}

// A plain row. It used to be `<tr role="button">` wrapped around its own move,
// edit and delete buttons, which stripped the row and cell semantics (no column
// headers read out) and nested interactive content; the way in is now a link or
// button in the name cell.
export function ListRow({ children }: { children: ReactNode }) {
  return (
    <TableRow
      className="border-t border-b-0 hover:bg-[var(--surface-hover)] border-border-subtle"
    >
      {children}
    </TableRow>
  )
}
