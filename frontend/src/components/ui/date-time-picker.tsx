import * as React from "react"
import { CalendarDays, ChevronLeft, ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { IconButton } from "@/components/ui/icon-button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  formatClockTime,
  formatDate,
  formatDateTime,
  parseClockTime,
  toDateKey,
  toLocalDateTimeValue,
} from "@/lib/datetime"
import { APP_LOCALE } from "@/lib/format"
import { cn } from "@/lib/utils"
import { useNow } from "@/hooks/useNow"

/*
 * A date + time picker in the design system's own controls: one button, showing
 * both, opens a popover with a small calendar grid and the time field under it.
 * It replaces the native `datetime-local` input, whose picker looks different in
 * every browser and ignores the app's theme.
 *
 * The value keeps the `datetime-local` wire format, `YYYY-MM-DDTHH:mm` in the
 * viewer's local time, so a form that used the native input keeps parsing it
 * the same way (lib/datetime's `toLocalDateTimeValue` builds it from a Date).
 *
 * Everything it prints is in the app locale, like every other date on the page:
 * month and weekday names in the calendar, and the time field in the trigger's
 * own 12-hour clock. A native `type="time"` field followed the browser instead,
 * so a German browser showed "22:00" under a button reading "10:00 PM".
 */

const DATE_PART = /^(\d{4})-(\d{2})-(\d{2})$/
const TIME_PART = /^\d{2}:\d{2}$/

/** ISO weeks: the grid starts on Monday. */
const WEEK_START = 1
/** 2024-01-01 was a Monday — any known Monday names the weekday columns. */
const WEEKDAYS = Array.from({ length: 7 }, (_, index) => new Date(2024, 0, 1 + index))

function parseDateKey(key: string): Date | null {
  const match = DATE_PART.exec(key)
  if (!match) return null
  return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
}

function splitValue(value: string): { date: string; time: string } {
  const [date = "", time = ""] = value.split("T")
  return {
    date: DATE_PART.test(date) ? date : "",
    time: TIME_PART.test(time.slice(0, 5)) ? time.slice(0, 5) : "",
  }
}

function addDays(date: Date, days: number): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days)
}

/** The same day `months` away, clamped to that month's last day (Jan 31 → Feb 28). */
function addMonths(date: Date, months: number): Date {
  const lastDay = new Date(date.getFullYear(), date.getMonth() + months + 1, 0).getDate()
  return new Date(date.getFullYear(), date.getMonth() + months, Math.min(date.getDate(), lastDay))
}

function sameDay(a: Date, b: Date): boolean {
  return toDateKey(a) === toDateKey(b)
}

/** Outside the `[min, max]` day keys; either end may be absent. */
function outOfRange(day: Date, min: string | undefined, max: string | undefined): boolean {
  const key = toDateKey(day)
  return (!!min && key < min) || (!!max && key > max)
}

/** `day` moved inside `[min, max]`, so the keyboard never lands on a disabled day. */
function clampDay(day: Date, min: string | undefined, max: string | undefined): Date {
  const low = min ? parseDateKey(min) : null
  const high = max ? parseDateKey(max) : null
  if (low && toDateKey(day) < toDateKey(low)) return low
  if (high && toDateKey(day) > toDateKey(high)) return high
  return day
}

/** The month's days in week rows; `null` pads the first and last week. */
function monthWeeks(month: Date): (Date | null)[][] {
  const first = new Date(month.getFullYear(), month.getMonth(), 1)
  const daysInMonth = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate()
  const lead = (first.getDay() - WEEK_START + 7) % 7
  const cells: (Date | null)[] = Array.from({ length: lead }, () => null)
  for (let day = 1; day <= daysInMonth; day += 1) {
    cells.push(new Date(month.getFullYear(), month.getMonth(), day))
  }
  while (cells.length % 7 !== 0) cells.push(null)
  const weeks: (Date | null)[][] = []
  for (let index = 0; index < cells.length; index += 7) weeks.push(cells.slice(index, index + 7))
  return weeks
}

function CalendarGrid({
  selected,
  focused,
  onFocusedChange,
  onSelect,
  focusRef,
  min,
  max,
}: {
  selected: Date | null
  focused: Date
  onFocusedChange: (date: Date) => void
  onSelect: (date: Date) => void
  /** Receives the button of the focused day, so the popover can focus it on open. */
  focusRef: React.RefObject<HTMLButtonElement | null>
  /** `YYYY-MM-DD` bounds; days outside them are disabled. */
  min?: string
  max?: string
}) {
  const today = new Date(useNow(60_000))
  const monthLabel = focused.toLocaleDateString(APP_LOCALE, { month: "long", year: "numeric" })
  // Set by a key press, so the effect below moves DOM focus only when the
  // keyboard moved the roving day — not on the popover's first render.
  const moveFocus = React.useRef(false)

  React.useEffect(() => {
    if (!moveFocus.current) return
    moveFocus.current = false
    focusRef.current?.focus()
  }, [focused, focusRef])

  const onKeyDown = (event: React.KeyboardEvent<HTMLTableElement>) => {
    const weekday = (focused.getDay() - WEEK_START + 7) % 7
    const next = (() => {
      switch (event.key) {
        case "ArrowLeft": return addDays(focused, -1)
        case "ArrowRight": return addDays(focused, 1)
        case "ArrowUp": return addDays(focused, -7)
        case "ArrowDown": return addDays(focused, 7)
        case "Home": return addDays(focused, -weekday)
        case "End": return addDays(focused, 6 - weekday)
        case "PageUp": return addMonths(focused, event.shiftKey ? -12 : -1)
        case "PageDown": return addMonths(focused, event.shiftKey ? 12 : 1)
        default: return null
      }
    })()
    if (!next) return
    event.preventDefault()
    moveFocus.current = true
    onFocusedChange(clampDay(next, min, max))
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <IconButton
          type="button"
          variant="ghost"
          className="size-7"
          label="Previous month"
          onClick={() => onFocusedChange(clampDay(addMonths(focused, -1), min, max))}
        >
          <ChevronLeft aria-hidden="true" className="size-4" />
        </IconButton>
        <div aria-live="polite" className="text-body font-medium">
          {monthLabel}
        </div>
        <IconButton
          type="button"
          variant="ghost"
          className="size-7"
          label="Next month"
          onClick={() => onFocusedChange(clampDay(addMonths(focused, 1), min, max))}
        >
          <ChevronRight aria-hidden="true" className="size-4" />
        </IconButton>
      </div>
      {/* A grid, not a list of buttons: arrow keys move by day and week, Page
          Up/Down by month, and only the focused day is in the tab order. */}
      <table role="grid" aria-label={monthLabel} className="w-full border-collapse" onKeyDown={onKeyDown}>
        <thead>
          <tr>
            {WEEKDAYS.map(day => (
              <th
                key={day.getDay()}
                scope="col"
                abbr={day.toLocaleDateString(APP_LOCALE, { weekday: "long" })}
                className="text-fg-tertiary pb-1 text-center text-caption font-normal"
              >
                {day.toLocaleDateString(APP_LOCALE, { weekday: "narrow" })}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {monthWeeks(focused).map((week, weekIndex) => (
            <tr key={weekIndex}>
              {week.map((day, dayIndex) => {
                if (!day) return <td key={dayIndex} />
                const isSelected = !!selected && sameDay(day, selected)
                const isFocused = sameDay(day, focused)
                const isDisabled = outOfRange(day, min, max)
                return (
                  <td key={dayIndex} aria-selected={isSelected} className="p-0 text-center">
                    <button
                      ref={isFocused ? focusRef : undefined}
                      type="button"
                      tabIndex={isFocused ? 0 : -1}
                      aria-label={day.toLocaleDateString(APP_LOCALE, {
                        weekday: "long",
                        month: "long",
                        day: "numeric",
                        year: "numeric",
                      })}
                      aria-current={sameDay(day, today) ? "date" : undefined}
                      disabled={isDisabled}
                      onClick={() => onSelect(day)}
                      className={cn(
                        "inline-flex size-8 items-center justify-center rounded-md text-body outline-none transition-colors",
                        "hover:bg-surface-hover focus-visible:ring-ring/50 focus-visible:ring-[3px]",
                        "disabled:pointer-events-none disabled:text-fg-faint disabled:opacity-50",
                        sameDay(day, today) && !isSelected && "font-semibold text-primary",
                        isSelected && "bg-accent-solid text-accent-solid-fg hover:bg-accent-solid/90",
                      )}
                    >
                      {day.getDate()}
                    </button>
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/**
 * The time under the calendar: a text field in the app's 12-hour clock. It
 * shows the value formatted ("9:30 AM") and takes what is typed in either
 * clock; each keystroke that reads as a time is sent, and leaving the field
 * puts back the formatted value of the last one that did.
 */
function TimeField({
  value,
  onChange,
  onEnter,
  label,
  inputRef,
}: {
  /** `HH:mm`. */
  value: string
  onChange: (time: string) => void
  onEnter: () => void
  label: string
  inputRef: React.RefObject<HTMLInputElement | null>
}) {
  // What is being typed; null while the field shows the value itself.
  const [draft, setDraft] = React.useState<string | null>(null)
  const invalid = draft !== null && draft.trim() !== "" && parseClockTime(draft) === null
  return (
    <Input
      ref={inputRef}
      type="text"
      autoComplete="off"
      spellCheck={false}
      aria-label={label}
      aria-invalid={invalid || undefined}
      value={draft ?? formatClockTime(value)}
      onChange={event => {
        setDraft(event.target.value)
        const time = parseClockTime(event.target.value)
        if (time) onChange(time)
      }}
      onBlur={() => setDraft(null)}
      onKeyDown={event => {
        if (event.key !== "Enter") return
        event.preventDefault()
        setDraft(null)
        onEnter()
      }}
      className="h-8 w-[104px] text-body md:text-body tnum"
    />
  )
}

export interface DateTimePickerProps {
  /** `YYYY-MM-DDTHH:mm` in local time, or '' for no value. */
  value: string
  onChange: (value: string) => void
  /** Id of the button, so a `<Label htmlFor>` can point at the control. */
  id?: string
  /** Names the control; the button's name adds the picked moment, the time field extends it. */
  label: string
  "aria-describedby"?: string
  "aria-invalid"?: boolean
  "aria-required"?: boolean
  /** Offers a Clear button, which sends '' (an optional field). */
  clearable?: boolean
  disabled?: boolean
  className?: string
}

export function DateTimePicker({
  value,
  onChange,
  id,
  label,
  "aria-describedby": describedBy,
  "aria-invalid": invalid,
  "aria-required": required,
  clearable,
  disabled,
  className,
}: DateTimePickerProps) {
  const { date, time } = splitValue(value)
  const selected = parseDateKey(date)
  const [open, setOpen] = React.useState(false)
  const now = useNow(60_000)
  const [focused, setFocused] = React.useState<Date>(() => selected ?? new Date(now))
  const focusRef = React.useRef<HTMLButtonElement | null>(null)

  const onOpenChange = (next: boolean) => {
    // Each visit starts on the chosen day (or today), not where the last one left off.
    if (next) setFocused(selected ?? new Date())
    setOpen(next)
  }

  const timeRef = React.useRef<HTMLInputElement | null>(null)
  // The time shown before a day is picked; it is sent with the day.
  const shownTime = time || "09:00"

  const selectDate = (day: Date) => {
    onChange(`${toDateKey(day)}T${shownTime}`)
    // The popover stays open: the time is the next thing to set.
    setFocused(day)
    timeRef.current?.focus()
  }

  // TimeField sends only a whole `HH:mm`: a cleared or half-typed time sends
  // nothing, and the last full value stands.
  const changeTime = (nextTime: string) => {
    onChange(`${date || toDateKey(focused)}T${nextTime}`)
  }

  const pickNow = () => {
    const current = new Date()
    onChange(toLocalDateTimeValue(current))
    setFocused(current)
  }

  // The app's own date-time format, so the button reads like every other
  // timestamp on the page ("Oct 8, 2026, 10:00 PM").
  const shown = date ? formatDateTime(`${date}T${shownTime}`) : ""

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <Button
          id={id}
          type="button"
          variant="outline"
          disabled={disabled}
          aria-describedby={describedBy}
          aria-invalid={invalid || undefined}
          aria-required={required || undefined}
          // The wire value, for tests and tools that read the control.
          data-value={date ? `${date}T${shownTime}` : ""}
          // An explicit name, not an sr-only prefix: name computation trims
          // each inline child and joins them without a space.
          aria-label={`${label}: ${shown || "none picked"}`}
          // The size of the text fields beside it in a form.
          className={cn("h-8 justify-start gap-1.5 px-2.5 text-body-sm font-normal tnum", className)}
        >
          <CalendarDays aria-hidden="true" className="size-3.5 text-fg-tertiary" />
          {shown || <span className="text-fg-tertiary">Pick date and time</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="w-auto p-3"
        aria-label={`${label}: choose a date and time`}
        onOpenAutoFocus={event => {
          // Straight onto the chosen day, as a date picker's keyboard users expect.
          event.preventDefault()
          focusRef.current?.focus()
        }}
      >
        <CalendarGrid
          selected={selected}
          focused={focused}
          onFocusedChange={setFocused}
          onSelect={selectDate}
          focusRef={focusRef}
        />
        <div className="mt-3 flex items-center gap-2 border-t border-border pt-3">
          <TimeField
            inputRef={timeRef}
            label={`${label}, time`}
            value={shownTime}
            onChange={changeTime}
            // Enter confirms, as in a form field, without submitting the form.
            onEnter={() => setOpen(false)}
          />
          <Button type="button" variant="ghost" onClick={pickNow}>
            Now
          </Button>
          {clearable && date && (
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                onChange("")
                setOpen(false)
              }}
            >
              Clear
            </Button>
          )}
          <Button type="button" className="ml-auto" onClick={() => setOpen(false)}>
            Done
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  )
}


export interface DatePickerProps {
  /** `YYYY-MM-DD`, or '' for no value. */
  value: string
  onChange: (value: string) => void
  /** Id of the date button, so a `<Label htmlFor>` can point at the control. */
  id?: string
  /** Names the control; the button's name adds the picked day. */
  label: string
  /** `YYYY-MM-DD` bounds; days outside them cannot be picked. */
  min?: string
  max?: string
  "aria-describedby"?: string
  "aria-invalid"?: boolean
  /** Offers a Clear button, which sends '' (a filter that can be lifted). */
  clearable?: boolean
  disabled?: boolean
  className?: string
}

/**
 * The date half of {@link DateTimePicker} on its own, for a day filter: the
 * value is the native `type="date"` wire format, `YYYY-MM-DD`, so a caller
 * that read a date input keeps parsing it the same way (F27).
 */
export function DatePicker({
  value,
  onChange,
  id,
  label,
  min,
  max,
  "aria-describedby": describedBy,
  "aria-invalid": invalid,
  clearable,
  disabled,
  className,
}: DatePickerProps) {
  const date = DATE_PART.test(value) ? value : ""
  const selected = parseDateKey(date)
  const [open, setOpen] = React.useState(false)
  const [focused, setFocused] = React.useState<Date>(() => clampDay(selected ?? new Date(), min, max))
  const focusRef = React.useRef<HTMLButtonElement | null>(null)

  const onOpenChange = (next: boolean) => {
    if (next) setFocused(clampDay(selected ?? new Date(), min, max))
    setOpen(next)
  }

  const selectDate = (day: Date) => {
    if (outOfRange(day, min, max)) return
    onChange(toDateKey(day))
    setOpen(false)
  }

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <Button
          id={id}
          type="button"
          variant="outline"
          disabled={disabled}
          aria-describedby={describedBy}
          aria-invalid={invalid || undefined}
          data-value={date}
          aria-label={`${label}: ${date ? formatDate(date) : "none picked"}`}
          className={cn("h-8 justify-start gap-1.5 px-2.5 text-body font-normal", className)}
        >
          <CalendarDays aria-hidden="true" className="size-3.5 text-fg-tertiary" />
          {date ? formatDate(date) : <span className="text-fg-tertiary">Pick a date</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="w-auto p-3"
        aria-label={`${label}: choose a date`}
        onOpenAutoFocus={event => {
          event.preventDefault()
          focusRef.current?.focus()
        }}
      >
        <CalendarGrid
          selected={selected}
          focused={focused}
          onFocusedChange={setFocused}
          onSelect={selectDate}
          focusRef={focusRef}
          min={min}
          max={max}
        />
        {clearable && date && (
          <div className="mt-3 flex justify-end border-t border-border pt-3">
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                onChange("")
                setOpen(false)
              }}
            >
              Clear
            </Button>
          </div>
        )}
      </PopoverContent>
    </Popover>
  )
}
