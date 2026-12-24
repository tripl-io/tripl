import { type ReactNode, useId } from 'react'
import { Checkbox } from '@/components/ui/checkbox'
import {
  FieldControlIdContext,
  createFieldControlIdSlot,
} from '@/components/settings/field-control-id'
import { FormRow } from '@/components/ui/form-row'
import { fieldErrorId } from '@/lib/fieldErrors'
import { PageHeader } from '@/components/primitives/page-header'
import { Toggle } from './kit-parts/KitControls'

export {
  NativeSelect,
  RadioCards,
  TextArea,
  TextInput,
  Toggle,
} from './kit-parts/KitControls'
export type {
  RadioCardOption,
  SelectOption,
  SelectOptionGroup,
} from './kit-parts/KitControls'
export { Panel, SettingsSaveBar } from './kit-parts/KitPanels'
export type { PanelSubtitleTone, PanelTone } from './kit-parts/KitPanels'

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
