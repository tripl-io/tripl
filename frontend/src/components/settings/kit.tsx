import {
  type KeyboardEvent,
  type ReactNode,
  type Ref,
  type TextareaHTMLAttributes,
  useId,
  useRef,
} from 'react'
import { ChevronDown, Save } from 'lucide-react'
import { Checkbox } from '@/components/ui/checkbox'
import { Switch } from '@/components/ui/switch'
import {
  FieldControlIdContext,
  createFieldControlIdSlot,
  useFieldControl,
  useFieldControlId,
} from '@/components/settings/field-control-id'
import {
  INPUT_BASE,
  INPUT_CLASS,
  INPUT_DISABLED,
  INPUT_EDGE,
  INPUT_FONT_SIZE,
  INPUT_RADIUS,
} from '@/components/settings/input-style'
import { Button } from '@/components/ui/button'
import { SaveBar } from '@/components/forms/SaveBar'
import { FormRow } from '@/components/ui/form-row'
import { fieldErrorId } from '@/lib/fieldErrors'
import { PageHeader } from '@/components/primitives/page-header'
import { cn } from '@/lib/utils'

/**
 * Settings control kit — the shared form primitives for the full-takeover
 * Settings area. Recreated in React+TS from the design mockup
 * (design/tripl/project/settings-kit.jsx). These compose raw elements with the
 * project's design tokens (var(--*)) rather than the shadcn UI kit, so the
 * dense, card-driven settings idiom stays self-contained and consistent with
 * the redesigned BranchesTab / ReconciliationPage page style.
 *
 * Rules for picking a control (apply them in new code and when touching old):
 *
 * - On/off: `Switch` (`Toggle` / `ToggleRow` here wrap `ui/Switch`, the one
 *   implementation) APPLIES IMMEDIATELY on change. `ui/Checkbox` (`CheckboxRow`
 *   here) is a value that is part of a form saved with a Save button, and the row-select box in
 *   tables. Add/Run/Create parameters count as save-later. Never a raw `<input type="checkbox">`.
 * - Select: `NativeSelect` (here) is the default for every form field; a raw
 *   `<select>` is lint-forbidden in pages. The Radix `ui/Select` is allowed
 *   only where the native one cannot do the job: options with icons or a
 *   second line, a trigger that is a compact chip in a toolbar or filter bar
 *   (FilterSelect), or a list that needs search (use a combobox then).
 *   Never mix the two inside one form.
 * - Field: wrap every labelled control in `Field` (label, required/optional
 *   marker, hint, error live inside it). No hand-built `Label` + grid, no
 *   literal "(optional)" text; use `required` or `optional`.
 * - Save: a settings page with a draft uses `SettingsSaveBar` (top). A long
 *   authoring form uses `forms/SaveBar` (bottom). A dialog uses
 *   `forms/DialogFormFooter`. One save model per page.
 * - Cards: `SCard` (settings rows), `Panel` (page sections with a header
 *   bar) and `ui/Card` share one geometry (`rounded-card`, 1px `--border`,
 *   `--surface`, `px-4 py-3` header, 16px gutter). Pick by content, not look.
 */

// ───────── Page header ─────────
/**
 * The settings pages' header: the shared `PageHeader` with the settings
 * rhythm (a 28px gap before the first card).
 */
export function SHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  /** The nav group, e.g. "Settings". */
  eyebrow?: string
  title: string
  /** Text, or text with a link in it (PageHeader takes either). */
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <PageHeader
      className="mb-7"
      eyebrow={eyebrow}
      title={title}
      description={description}
      actions={actions}
    />
  )
}

// ───────── Section card ─────────
/**
 * A settings section: the `Panel` geometry with an optional
 * icon well, a description under the title and a sunken footer. Same radius
 * (`rounded-card`), header padding (`px-4 py-3`), 12.5px semibold title and
 * 16px side gutter as `Panel` and `ui/Card`; it used to be `rounded-xl` with an
 * 18px gutter and a 14px title. The kit rows (`Field`, `ToggleRow`,
 * `InfoRow`) share the 16px gutter so their text lines up with the title.
 */
export function SCard({
  title,
  description,
  icon,
  children,
  footer,
  tone,
  headingLevel = 2,
}: {
  title?: string
  description?: string
  icon?: ReactNode
  children?: ReactNode
  footer?: ReactNode
  tone?: 'danger'
  /**
   * 2 by default: settings cards are the first level under each settings
   * page's h1. 3 for a card nested under another heading.
   */
  headingLevel?: 2 | 3
}) {
  const headingId = useId()
  const Heading = headingLevel === 3 ? 'h3' : 'h2'
  const borderColor =
    tone === 'danger' ? 'color-mix(in oklab, var(--danger) 40%, var(--border))' : 'var(--border)'
  return (
    <section
      className="mb-5 overflow-hidden rounded-card border border-border bg-surface"
      style={tone === 'danger' ? { borderColor } : undefined}
      aria-labelledby={title ? headingId : undefined}
    >
      {(title || description) && (
        <header
          className="flex items-start gap-[11px] px-4 py-3"
          style={{ borderBottom: children ? '1px solid var(--border-subtle)' : 'none' }}
        >
          {icon && (
            <div
              className="flex h-[30px] w-[30px] shrink-0 items-center justify-center rounded-lg"
              style={{
                background: tone === 'danger' ? 'var(--danger-soft)' : 'var(--bg-sunken)',
                border: '1px solid var(--border-subtle)',
                color: tone === 'danger' ? 'var(--danger)' : 'var(--fg-muted)',
              }}
            >
              {icon}
            </div>
          )}
          <div className="min-w-0 flex-1">
            {/* h2, not h3, by default: settings cards are the first level
                under each settings page's h1, so h3 made the outline read
                1 → 3. No heading at all for a card with only a
                description — it used to emit an empty <h2>. */}
            {title && (
              <Heading
                id={headingId}
                className="m-0 text-body-sm font-semibold"
                style={{ color: tone === 'danger' ? 'var(--danger)' : 'var(--fg)' }}
              >
                {title}
              </Heading>
            )}
            {description && (
              <p
                className="mt-1 text-body-sm leading-[1.5] text-fg-tertiary"
              >
                {description}
              </p>
            )}
          </div>
        </header>
      )}
      {children}
      {footer && (
        <footer
          className="flex items-center gap-2.5 px-4 py-3 border-t border-border-subtle bg-bg-sunken"
        >
          {footer}
        </footer>
      )}
    </section>
  )
}

// ───────── Field row ─────────

export function Field({
  label,
  labelRight,
  hint,
  children,
  stacked,
  last,
  htmlFor,
  required,
  optional,
  error,
  errorId: ownErrorId,
  announceError = true,
  labelWidth,
}: {
  label: string
  /** Optional node rendered inline to the right of the label (e.g. a source badge). */
  labelRight?: ReactNode
  hint?: ReactNode
  children: ReactNode
  stacked?: boolean
  last?: boolean
  /**
   * Marks the row required: a visual asterisk beside the label, and
   * `aria-required` on the control the label names — the part a screen reader
   * uses, where a bare red "*" was colour-only and read as "star".
   */
  required?: boolean
  /**
   * Marks the row optional with a quiet "Optional" tag beside the label. Use
   * it in a form where most fields are required; never write "(optional)"
   * into the label text. Ignored when `required`.
   */
  optional?: boolean
  /**
   * The row's validation message. Rendered under the control, announced as it
   * appears, and tied to the control through `aria-describedby` plus
   * `aria-invalid`. The five page-level wrappers that grew around this
   * Field to show errors did none of the three.
   */
  error?: ReactNode
  /**
   * The control this row's label names. `false` for a row that holds no
   * labelable control at all — an avatar with two buttons, a role chip — where
   * a generated `htmlFor` can only dangle.
   */
  htmlFor?: string | false
  /**
   * The error message's id, when something else links to it — a form's error
   * summary jumps to `fieldErrorId(control)` (lib/fieldErrors.ts). Generated
   * otherwise.
   */
  errorId?: string
  /**
   * Announce the message as it appears (`role="alert"`). Off in a form whose
   * error summary already announces every problem at once, where one alert
   * per field on top of it is noise.
   */
  announceError?: boolean
  /** The caption column's width from `sm` up, in px (FormRow's default 232). */
  labelWidth?: number
}) {
  const generatedId = useId()
  // The lib/fieldErrors convention when the row names its control, so an error
  // summary can link to `fieldErrorId(control)` without being told the id.
  const errorId = ownErrorId ?? (typeof htmlFor === 'string' ? fieldErrorId(htmlFor) : `${generatedId}-error`)
  const hasError = error !== undefined && error !== null && error !== false && error !== ''
  const controlId = htmlFor === false ? null : (htmlFor ?? generatedId)
  // Fresh per render so the id follows the row's current first control; the
  // slot itself refuses to hand it to a second one (see field-control-id.ts).
  const slot =
    controlId === null
      ? null
      : createFieldControlIdSlot(controlId, {
          describedBy: hasError ? errorId : undefined,
          invalid: hasError || undefined,
          required: required || undefined,
        })
  // The asterisk is the sighted half; `aria-required` on the control is the
  // announced half, so the mark itself stays out of the label's name.
  const requiredMark = required ? (
    <span aria-hidden="true" className="ml-0.5 text-danger">
      *
    </span>
  ) : null
  const optionalMark =
    optional && !required ? (
      <span className="ml-1.5 text-body-sm font-normal text-fg-tertiary">Optional</span>
    ) : null
  const caption = (
    <>
      <div className="flex items-center gap-2">
        {/* The star sits BESIDE the label element, not inside it: inside, it
            became part of the label's text ("Name*"), which is what
            getByLabelText and some screen readers match the control by. */}
        <span className="inline-flex items-baseline">
          {controlId === null ? (
            <span id={generatedId} className="block text-body font-medium text-fg">
              {label}
            </span>
          ) : (
            <label htmlFor={controlId} className="block text-body font-medium text-fg">
              {label}
            </label>
          )}
          {requiredMark}
          {optionalMark}
        </span>
        {labelRight}
      </div>
      {hint && (
        <div className="mt-[3px] text-body-sm leading-[1.45] text-fg-tertiary">
          {hint}
        </div>
      )}
    </>
  )
  const errorLine = hasError ? (
    <p id={errorId} role={announceError ? 'alert' : undefined} className="mt-1.5 text-body-sm leading-[1.45] text-danger">
      {error}
    </p>
  ) : null
  const control = (
    <>
      {slot ? (
        <FieldControlIdContext.Provider value={slot}>{children}</FieldControlIdContext.Provider>
      ) : (
        children
      )}
      {errorLine}
    </>
  )
  // A row with no control is named as a group instead, so the two buttons or
  // the chip inside it are still announced under "Avatar" / "Role".
  const rowProps = {
    role: controlId === null ? 'group' : undefined,
    'aria-labelledby': controlId === null ? generatedId : undefined,
    style: { borderBottom: last ? 'none' : '1px solid var(--border-subtle)' },
  }
  if (stacked) {
    return (
      <div {...rowProps} className="block px-4 py-[15px]">
        <div style={{ marginBottom: 9 }}>{caption}</div>
        <div className="min-w-0 flex-1">{control}</div>
      </div>
    )
  }
  // Side-by-side label + control only once the row is 560px wide (FormRow). The 232px label gutter plus
  // its 24px gap left a phone's control column ~100px wide, so the Name/Slug
  // inputs measured 22px and ran off-screen.
  return (
    <FormRow
      {...rowProps}
      caption={caption}
      labelWidth={labelWidth}
      captionClassName="@min-[560px]:pt-1.5"
      className="px-4 py-[15px]"
    >
      {control}
    </FormRow>
  )
}

// ───────── Toggle row ─────────
export function ToggleRow({
  label,
  labelRight,
  hint,
  value,
  onChange,
  last,
  disabled,
}: {
  label: string
  /** Optional node rendered inline to the right of the label (e.g. a source badge). */
  labelRight?: ReactNode
  hint?: ReactNode
  value: boolean
  onChange?: (value: boolean) => void
  last?: boolean
  disabled?: boolean
}) {
  const labelId = useId()
  const hintId = useId()
  return (
    <div
      className="flex items-center gap-[18px] px-4 py-[14px]"
      style={{ borderBottom: last ? 'none' : '1px solid var(--border-subtle)' }}
    >
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-body font-medium">
          <span id={labelId}>{label}</span>
          {labelRight}
        </div>
        {hint && (
          <div id={hintId} className="mt-[3px] text-body-sm leading-[1.45] text-fg-tertiary">
            {hint}
          </div>
        )}
      </div>
      <Toggle
        value={value}
        onChange={onChange}
        disabled={disabled}
        aria-labelledby={labelId}
        aria-describedby={hint ? hintId : undefined}
      />
    </div>
  )
}

// ───────── Checkbox row ─────────
/**
 * ToggleRow's twin for a value that is part of a form saved with a Save
 * button: the same card row, with a `ui/Checkbox` in front of the label. Use
 * `ToggleRow` only for a switch that applies the moment it is flipped.
 */
export function CheckboxRow({
  label,
  labelRight,
  hint,
  value,
  onChange,
  last,
  disabled,
}: {
  label: string
  labelRight?: ReactNode
  hint?: ReactNode
  value: boolean
  onChange?: (value: boolean) => void
  last?: boolean
  disabled?: boolean
}) {
  const labelId = useId()
  const boxId = useId()
  const hintId = useId()
  return (
    <div
      className="flex items-start gap-3 px-4 py-[14px]"
      style={{ borderBottom: last ? 'none' : '1px solid var(--border-subtle)' }}
    >
      <Checkbox
        id={boxId}
        className="mt-[3px]"
        checked={value}
        onCheckedChange={(next) => onChange?.(next === true)}
        disabled={disabled}
        aria-labelledby={labelId}
        aria-describedby={hint ? hintId : undefined}
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-body font-medium">
          <label id={labelId} htmlFor={boxId} className={disabled ? undefined : 'cursor-pointer'}>{label}</label>
          {labelRight}
        </div>
        {hint && (
          <div id={hintId} className="mt-[3px] text-body-sm leading-[1.45] text-fg-tertiary">
            {hint}
          </div>
        )}
      </div>
    </div>
  )
}

// ───────── Read-only info row ─────────
export function InfoRow({
  label,
  value,
  mono = true,
  last,
}: {
  label: ReactNode
  value: ReactNode
  mono?: boolean
  last?: boolean
}) {
  return (
    // Stacks below 560px like `Field`: a fixed 200px caption left a phone
    // ~100px for the value, so scan and destination names truncated to a few
    // letters. A string value that still truncates carries a `title`.
    <FormRow
      labelWidth={200}
      caption={
        <span className="text-body-sm text-fg-tertiary">
          {label}
        </span>
      }
      className="gap-1 px-4 py-[11px] @min-[560px]:items-center @min-[560px]:gap-4"
      style={{ borderBottom: last ? 'none' : '1px solid var(--border-subtle)' }}
    >
      <span
        className={mono ? 'mono block truncate text-body-sm text-fg' : 'block truncate text-body-sm text-fg'}
        title={typeof value === 'string' || typeof value === 'number' ? String(value) : undefined}
      >
        {value}
      </span>
    </FormRow>
  )
}

// ───────── Toggle control ─────────
export function Toggle({
  value,
  onChange,
  disabled,
  'aria-labelledby': ariaLabelledby,
  'aria-label': ariaLabel,
  'aria-describedby': ariaDescribedby,
}: {
  value: boolean
  onChange?: (value: boolean) => void
  disabled?: boolean
  'aria-labelledby'?: string
  'aria-label'?: string
  'aria-describedby'?: string
}) {
  // The one switch: ui/Switch, which owns the track colours (off is the 3:1
  // `--input` token, on the bright `--accent`; see theme-contrast.test.ts).
  return (
    <Switch
      checked={value}
      onCheckedChange={(next) => onChange?.(next)}
      disabled={disabled}
      aria-labelledby={ariaLabelledby}
      aria-label={ariaLabel}
      aria-describedby={ariaDescribedby}
    />
  )
}

// ───────── Text input ─────────

export function TextInput({
  value,
  onChange,
  placeholder,
  mono,
  prefix,
  suffix,
  type = 'text',
  disabled,
  id,
  ref,
  required,
  readOnly,
  list,
  autoComplete,
  'aria-label': ariaLabel,
  'aria-required': ariaRequired,
  'aria-invalid': ariaInvalid,
  'aria-describedby': ariaDescribedBy,
}: {
  value: string
  onChange?: (value: string) => void
  placeholder?: string
  mono?: boolean
  prefix?: ReactNode
  suffix?: string
  type?: 'text' | 'password' | 'number' | 'email'
  disabled?: boolean
  id?: string
  /** React 19 passes `ref` as a prop; forwarded to the <input>. */
  ref?: Ref<HTMLInputElement>
  required?: boolean
  readOnly?: boolean
  /** Id of a <datalist> offering suggestions. */
  list?: string
  autoComplete?: string
  'aria-label'?: string
  'aria-required'?: boolean
  /** Set by a form row that shows a validation message for this control. */
  'aria-invalid'?: boolean
  'aria-describedby'?: string
}) {
  const { id: controlId, aria: fieldAria } = useFieldControl(id)
  const input = (
    <input
      id={controlId}
      ref={ref}
      type={type}
      value={value}
      placeholder={placeholder}
      disabled={disabled}
      required={required}
      readOnly={readOnly}
      list={list}
      autoComplete={autoComplete}
      aria-label={ariaLabel}
      aria-required={ariaRequired ?? fieldAria.required}
      aria-invalid={(ariaInvalid ?? fieldAria.invalid) || undefined}
      aria-describedby={ariaDescribedBy ?? fieldAria.describedBy}
      onChange={(e) => onChange?.(e.target.value)}
      className={cn(INPUT_CLASS, mono && 'mono')}
      style={{
        ...INPUT_BASE,
        // Before the affix branches, not after: INPUT_DISABLED rewrites the
        // whole `border` shorthand and would put back the edge they remove.
        ...(disabled ? INPUT_DISABLED : {}),
        ...(prefix
          ? { borderTopLeftRadius: 0, borderBottomLeftRadius: 0, borderLeft: 'none' }
          : {}),
        ...(suffix
          ? { borderTopRightRadius: 0, borderBottomRightRadius: 0, borderRight: 'none' }
          : {}),
        // Beside an affix the box takes what the affix leaves, but never less
        // than room for a short value: a long prefix (the project address on
        // Project › General) used to squeeze it to a sliver.
        ...(prefix || suffix ? { flex: '1 1 0', minWidth: '12ch' } : {}),
      }}
    />
  )
  if (!prefix && !suffix) return input
  return (
    <div className="flex items-stretch">
      {prefix && (
        <Affix side="left" disabled={disabled}>
          {prefix}
        </Affix>
      )}
      {input}
      {suffix && (
        <Affix side="right" disabled={disabled}>
          {suffix}
        </Affix>
      )}
    </div>
  )
}

function Affix({
  side,
  children,
  disabled,
}: {
  side: 'left' | 'right'
  children: ReactNode
  disabled?: boolean
}) {
  // The affix is glued to the input, so it has to take the same treatment:
  // a live chip welded to a dashed dead box reads as neither.
  const edge = disabled ? '1px dashed var(--border-strong)' : INPUT_EDGE
  // One line, always: a wrapped affix grew taller than the 32px input beside
  // it. When there is no room, a left affix loses its start, not the end next
  // to the value (`…/o/acme/p/` still reads as the address); the title keeps
  // the whole text.
  const text = typeof children === 'string' ? children : undefined
  return (
    <span
      className="mono flex items-center text-body-sm"
      title={text}
      style={{
        minWidth: 0,
        whiteSpace: 'nowrap',
        overflow: 'hidden',
        padding: '0 10px',
        color: 'var(--fg-subtle)',
        background: disabled ? 'transparent' : 'var(--bg-sunken)',
        border: edge,
        borderLeft: side === 'left' ? edge : 'none',
        borderRight: side === 'right' ? edge : 'none',
        borderRadius:
          side === 'left' ? `${INPUT_RADIUS} 0 0 ${INPUT_RADIUS}` : `0 ${INPUT_RADIUS} ${INPUT_RADIUS} 0`,
      }}
    >
      {side === 'left' ? (
        // rtl on the clip box moves the ellipsis to the start; the inner ltr
        // span keeps the slashes in reading order.
        <span
          className="block min-w-0 overflow-hidden text-ellipsis"
          style={{ direction: 'rtl' }}
        >
          <span dir="ltr">{children}</span>
        </span>
      ) : (
        <span className="block min-w-0 overflow-hidden text-ellipsis">{children}</span>
      )}
    </span>
  )
}

// ───────── Textarea ─────────
export function TextArea({
  value,
  onChange,
  placeholder,
  rows = 3,
  autoGrow = false,
  mono,
  disabled,
  id,
  maxLength,
  'aria-required': ariaRequired,
  'aria-invalid': ariaInvalid,
  'aria-describedby': ariaDescribedBy,
}: {
  value: string
  onChange?: (value: string) => void
  placeholder?: string
  rows?: number
  /** The most characters the field takes, as the API limits it. */
  maxLength?: number
  /**
   * Grow with the text from `rows` lines up to 8, then scroll. A fixed box cut
   * a longer description through the middle of a line and read as broken
   * rather than scrollable. Browsers without `field-sizing` keep the
   * fixed `rows` height.
   */
  autoGrow?: boolean
  mono?: boolean
  disabled?: boolean
  id?: string
  'aria-required'?: boolean
  'aria-invalid'?: boolean
  'aria-describedby'?: string
}) {
  const { id: controlId, aria: fieldAria } = useFieldControl(id)
  const props: TextareaHTMLAttributes<HTMLTextAreaElement> = {
    id: controlId,
    rows,
    value,
    placeholder,
    disabled,
    maxLength,
    'aria-required': ariaRequired ?? fieldAria.required,
    'aria-invalid': (ariaInvalid ?? fieldAria.invalid) || undefined,
    'aria-describedby': ariaDescribedBy ?? fieldAria.describedBy,
    onChange: (e) => onChange?.(e.target.value),
  }
  return (
    <textarea
      {...props}
      className={cn(INPUT_CLASS, mono && 'mono', autoGrow && 'field-sizing-content')}
      style={{
        width: '100%',
        // 18px = the vertical padding plus the two border lines.
        ...(autoGrow ? { minHeight: `calc(${rows}lh + 18px)`, maxHeight: 'calc(8lh + 18px)' } : {}),
        borderRadius: INPUT_RADIUS,
        border: INPUT_EDGE,
        background: 'var(--bg)',
        color: 'var(--fg)',
        fontSize: INPUT_FONT_SIZE,
        padding: '8px 10px',
        lineHeight: 1.5,
        resize: 'vertical',
        ...(disabled ? INPUT_DISABLED : {}),
      }}
    />
  )
}

// ───────── NativeSelect ─────────
export type SelectOption = string | { value: string; label: string; disabled?: boolean }
export type SelectOptionGroup = { label: string; options: readonly SelectOption[] }

function renderOption(o: SelectOption) {
  return typeof o === 'string' ? (
    <option key={o} value={o}>
      {o}
    </option>
  ) : (
    <option key={o.value} value={o.value} disabled={o.disabled}>
      {o.label}
    </option>
  )
}

/**
 * The kit's native `<select>`. Named for what it is: `ui/select` exports a
 * `Select` too (the Radix listbox), and the shared name invited importing the
 * wrong one. Pages use this rather than a raw `<select>` — Oxlint
 * enforces it for `src/pages/**` (tripl/no-raw-select, .oxlintrc.json).
 *
 * `options` render first, then each of `groups` as an `<optgroup>`; a
 * placeholder is an option with an empty value (`disabled` when the empty
 * answer is not allowed).
 */
export function NativeSelect({
  value,
  onChange,
  options,
  groups,
  disabled,
  id,
  ref,
  width = 'compact',
  size = 'default',
  active,
  'aria-required': ariaRequired,
  'aria-label': ariaLabel,
  'aria-invalid': ariaInvalid,
  'aria-describedby': ariaDescribedBy,
}: {
  value: string
  onChange?: (value: string) => void
  options: readonly SelectOption[]
  groups?: readonly SelectOptionGroup[]
  disabled?: boolean
  /**
   * `compact` (default) caps the select at 280px, for short enums beside a
   * button or in a toolbar. `fill` takes the whole control column of a form
   * row, so its right edge lines up with the text inputs above and below and
   * a long option label is not cut mid-word.
   */
  width?: 'compact' | 'fill'
  /** `sm` is 28px with caption text from `md` up, to sit beside `size="sm"` buttons. */
  size?: 'default' | 'sm'
  /** A filter is set: the accent border and soft fill the filter-bar chips use. */
  active?: boolean
  id?: string
  ref?: Ref<HTMLSelectElement>
  'aria-required'?: boolean
  'aria-label'?: string
  /** Set by a form row that shows a validation message for this control. */
  'aria-invalid'?: boolean
  'aria-describedby'?: string
}) {
  const { id: controlId, aria: fieldAria } = useFieldControl(id)
  const small = size === 'sm'
  return (
    <div className="relative" style={width === 'compact' ? { maxWidth: 280 } : undefined}>
      <select
        ref={ref}
        id={controlId}
        value={value}
        disabled={disabled}
        aria-required={ariaRequired ?? fieldAria.required}
        aria-label={ariaLabel}
        aria-invalid={(ariaInvalid ?? fieldAria.invalid) || undefined}
        aria-describedby={ariaDescribedBy ?? fieldAria.describedBy}
        onChange={(e) => onChange?.(e.target.value)}
        className={cn(INPUT_CLASS, 'w-full appearance-none')}
        style={{
          ...INPUT_BASE,
          // Caption text from `md` up; still 16px on phones, where anything
          // smaller makes iOS zoom the page on focus (see INPUT_FONT_SIZE).
          ...(small
            ? { height: 28, fontSize: 'clamp(var(--text-caption), calc((768px - 100vw) * 1000), 16px)', padding: '0 8px' }
            : {}),
          paddingRight: small ? 26 : 30,
          ...(active && !disabled
            ? { borderColor: 'var(--accent)', backgroundColor: 'var(--accent-soft)', color: 'var(--fg)' }
            : {}),
          ...(disabled ? INPUT_DISABLED : {}),
        }}
      >
        {options.map(renderOption)}
        {groups?.map((group) => (
          <optgroup key={group.label} label={group.label}>
            {group.options.map(renderOption)}
          </optgroup>
        ))}
      </select>
      {/* A disabled select still shows a chevron, so it gets dimmed to the
          border scale — at hint brightness it kept promising a menu. */}
      <ChevronDown
        className={cn(
          'pointer-events-none absolute top-1/2 size-3.5 -translate-y-1/2',
          small ? 'right-[9px]' : 'right-[11px]',
        )}
        style={{ color: disabled ? 'var(--border-strong)' : 'var(--fg-subtle)' }}
      />
    </div>
  )
}


// ───────── Radio cards ─────────
export type RadioCardOption = {
  value: string
  label: string
  description?: string
  icon?: ReactNode
  /**
   * Faded but still selectable: a choice whose prerequisite is missing, which
   * the card's description says. A checked card is never faded.
   */
  dimmed?: boolean
}

export function RadioCards({
  value,
  onChange,
  options,
  columns = 1,
  disabled,
  groupLabel,
}: {
  value: string
  onChange?: (value: string) => void
  options: readonly RadioCardOption[]
  columns?: number
  disabled?: boolean
  /** Accessible name for the radio group (required for WCAG 4.1.2). */
  groupLabel?: string
}) {
  // Adopt the enclosing Field's id too, so its <label htmlFor> resolves to a
  // real element instead of dangling. `groupLabel` still supplies
  // the accessible name — a <label> cannot name a non-labelable element.
  const groupId = useFieldControlId()
  const optionRefs = useRef<(HTMLButtonElement | null)[]>([])
  // One Tab stop for the whole group, on the checked card (or the first), and
  // arrow keys move the choice — the radio-group pattern. Every card used to be
  // its own Tab stop with no arrow-key roving.
  const checkedIndex = options.findIndex((o) => o.value === value)
  const tabStop = checkedIndex >= 0 ? checkedIndex : 0
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0
    if (step === 0 || disabled || options.length === 0) return
    event.preventDefault()
    const next = (index + step + options.length) % options.length
    const option = options[next]
    if (!option) return
    onChange?.(option.value)
    optionRefs.current[next]?.focus()
  }
  return (
    <div
      id={groupId}
      role="radiogroup"
      aria-label={groupLabel}
      className="grid gap-2"
      // `repeat(N, 1fr)` reads like N equal tracks but is not: 1fr is
      // minmax(auto, 1fr), and that `auto` floor is the item's min-content
      // width. On Plan branches the three Case style cards each kept their longest
      // unbreakable token ("order_completed", "orderCompleted", "Completed") and
      // came out 145 / 141 / 111px inside a 393px control column — 413px of
      // tracks, so the row spilled 19px past the panel padding every other
      // control respects and the third card's right border landed outside the
      // panel entirely. A zero floor makes N siblings render at
      // exactly 1/N and keeps the row inside its column.
      style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
    >
      {options.map((o, index) => {
        const active = value === o.value
        const dimmed = !!o.dimmed && !active
        return (
          <button
            key={o.value}
            ref={(el) => {
              optionRefs.current[index] = el
            }}
            type="button"
            role="radio"
            aria-checked={active}
            tabIndex={index === tabStop ? 0 : -1}
            disabled={disabled}
            onClick={() => onChange?.(o.value)}
            onKeyDown={(event) => onKeyDown(event, index)}
            data-dimmed={dimmed || undefined}
            className={`flex flex-col gap-0.5 rounded-card px-[13px] py-[11px] text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60${dimmed ? ' opacity-60' : ''}`}
            style={{
              border: `1px solid ${active ? 'var(--accent)' : 'var(--border)'}`,
              background: active ? 'var(--accent-soft)' : 'var(--bg)',
            }}
          >
            <span className="flex items-start gap-2.5">
              <span
                className="mt-px flex size-4 shrink-0 items-center justify-center rounded-full"
                // The ring is the control's indicator, so it answers to the
                // 3:1 form-control token like every other field edge.
                style={{
                  border: `1.5px solid ${active ? 'var(--accent)' : 'var(--input)'}`,
                }}
              >
                {active && (
                  <span
                    className="size-2 rounded-full bg-accent"
                  />
                )}
              </span>
              <span
                className="flex min-w-0 items-center gap-1.5 text-body-sm font-semibold text-fg"
              >
                {o.icon}
                {o.label}
              </span>
            </span>
            {o.description && (
              // Full card width rather than indented under the label. Equal
              // tracks alone do not make the row readable: at 3 columns in that
              // same 393px column each card is 125px, and the 25px radio gutter
              // took a third of the ~73px left for text — with the examples
              // measuring 87-90px, every card wrapped its example (and
              // "Title Case" wrapped its label too). Given the card's whole
              // ~98px inner width, all three labels and examples fit on one line
              // each, which is also what stops the row growing 48px of dead
              // space under the two that did not wrap.
              <span
                className="block text-caption leading-[1.4] text-fg-tertiary"
              >
                {o.description}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}

// ───────── Panel ─────────

export type PanelTone = 'warning' | 'danger'
export type PanelSubtitleTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral' | 'accent'

/**
 * Bordered surface card with a header bar (title + optional subtitle + optional
 * right slot). A tone tints the header (danger/warning soft). The one Panel:
 * the local replicas in BranchesTab, ReconciliationPage, EventTypesTab and the
 * scan screens had drifted (radius, padding, and a header that did not wrap on
 * phones) and are gone. `className` / `bodyClassName` cover what they
 * customised; a panel with neither title nor right slot drops the header.
 *
 * The one section card: `ui/Card` and `SCard` share its
 * geometry. Title 12.5px semibold, subtitle 11.5px; `footer` adds the sunken
 * action bar `SCard` has.
 */
export function Panel({
  title,
  subtitle,
  subtitleTone,
  right,
  tone,
  children,
  footer,
  headingLevel = 2,
  className,
  bodyClassName,
}: {
  /**
   * The section heading. A node, not only a string, so a page whose panel IS
   * the entity can name it in its own style (the branch detail shows the
   * branch name as a mono heading, #243).
   */
  title?: ReactNode
  subtitle?: ReactNode
  subtitleTone?: PanelSubtitleTone
  right?: ReactNode
  tone?: PanelTone
  children: ReactNode
  /** A sunken bar under the body for the section's actions (Save, Test). */
  footer?: ReactNode
  /** 2 under a page's h1 (the usual case); 3 when nested under an h2. */
  headingLevel?: 2 | 3
  /** Extra classes on the card (e.g. spacing). */
  className?: string
  /** Extra classes on the scrolling body. */
  bodyClassName?: string
}) {
  const headingId = useId()
  const Heading = headingLevel === 3 ? 'h3' : 'h2'
  const headerBg = tone ? `var(--${tone}-soft)` : 'transparent'
  const titleColor = tone ? `var(--${tone})` : 'var(--fg)'
  const subtitleColor = subtitleTone ? `var(--${subtitleTone})` : 'var(--fg-subtle)'
  return (
    <section
      className={cn('overflow-hidden rounded-card border', className, 'bg-surface border-border')}
      aria-labelledby={title ? headingId : undefined}
    >
      {/* The header wraps below `sm`-ish widths instead of pinning the right
          slot: callers hand it fixed-width search boxes and selects, and with a
          `shrink-0` slot the title collapsed to 0px while the last filter was
          sliced off by the section's `overflow-hidden`. The
          title keeps a 10rem basis so it never collapses again. */}
      {(title || right) && (
        <header
          className="flex flex-wrap items-center gap-2.5 border-b px-4 py-3"
          style={{ borderColor: 'var(--border-subtle)', background: headerBg }}
        >
          <div className="min-w-0 flex-1 basis-40">
            {/* A real heading, naming the section: panel pages had nothing
                between the h1 and the content, so heading navigation skipped
                every panel and each <section> was unnamed. */}
            {title && (
              <Heading id={headingId} className="m-0 text-body-sm font-semibold" style={{ color: titleColor }}>
                {title}
              </Heading>
            )}
            {subtitle && (
              <div className="mt-0.5 text-caption" style={{ color: subtitleColor }}>
                {subtitle}
              </div>
            )}
          </div>
          {right && (
            <div className="flex min-w-0 max-w-full flex-wrap items-center justify-end gap-2">
              {right}
            </div>
          )}
        </header>
      )}
      {/* Scrolls sideways so a wide table is never clipped by the rounded card
          (see .tripl-panel-body in index.css). */}
      <div data-slot="panel-body" className={cn('tripl-scroll-x tripl-panel-body', bodyClassName)}>
        {children}
      </div>
      {footer && (
        <footer
          data-slot="panel-footer"
          className="flex flex-wrap items-center gap-2.5 border-t px-4 py-3 border-border-subtle bg-bg-sunken"
        >
          {footer}
        </footer>
      )}
    </section>
  )
}

// ───────── Save bar ─────────

/**
 * The one save model for a settings page (SaveBar rules: settings = this bar
 * at the top, authoring forms = `forms/SaveBar` at the bottom, dialogs =
 * `DialogFormFooter`; never two on one page): a bar pinned to the top of
 * the scrolling pane with Discard and Save, so every page with a
 * draft saves the same way. It is the Platform pages' bar, lifted out so Project
 * General can drop its per-card footer Save buttons and use it too.
 *
 * Built on forms/SaveBar's `placement="top"`, so settings and authoring
 * forms share one bar (live status line, 40px touch buttons on phones). The
 * caller owns the draft: `dirty` enables both buttons,
 * `invalid` blocks Save and shows `invalidMessage`, `error` is the last save's
 * failure (announced), `note` says what saving does.
 */
export function SettingsSaveBar({
  note,
  warning,
  error,
  dirty,
  invalid = false,
  invalidMessage = 'Fix the highlighted fields to save.',
  pending = false,
  onDiscard,
  onSave,
  saveLabel = 'Save',
  className,
}: {
  note?: ReactNode
  /** A second, warning-toned line, e.g. "Also unsaved: Email, AI." */
  warning?: ReactNode
  error?: ReactNode
  dirty: boolean
  invalid?: boolean
  invalidMessage?: ReactNode
  pending?: boolean
  onDiscard: () => void
  onSave: () => void
  saveLabel?: string
  className?: string
}) {
  const status =
    note || warning ? (
      <>
        {note && <p className="m-0">{note}</p>}
        {warning && <p className="m-0 mt-1 text-(--warning)">{warning}</p>}
      </>
    ) : undefined
  return (
    <SaveBar placement="top" status={status} error={error} className={className}>
      {invalid && dirty && (
        <span className="text-body-sm text-(--danger)">{invalidMessage}</span>
      )}
      <Button type="button" variant="outline" onClick={onDiscard} disabled={!dirty || pending}>
        Discard
      </Button>
      {/* Both buttons keep the shared disabled surface (button-variants.ts), so
          with nothing to save neither one looks like the live action. */}
      <Button type="button" onClick={onSave} disabled={!dirty || invalid || pending}>
        <Save className="h-3.5 w-3.5" aria-hidden="true" />
        {pending ? 'Saving…' : saveLabel}
      </Button>
    </SaveBar>
  )
}
