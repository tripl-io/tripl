import {
  type KeyboardEvent,
  type ReactNode,
  type Ref,
  type TextareaHTMLAttributes,
  useRef,
} from 'react'
import { ChevronDown } from 'lucide-react'
import { Switch } from '@/components/ui/switch'
import {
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
import { cn } from '@/lib/utils'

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
