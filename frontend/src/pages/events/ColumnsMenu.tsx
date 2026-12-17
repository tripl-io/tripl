import { Check, LayoutGrid } from 'lucide-react'
import type { FieldDefinition, MetaFieldDefinition } from '@/types'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { LAST_SEEN_COL_KEY } from './utils'
import { EVENT_COLUMNS } from './eventColumns'
import { HEALTH_COL_KEY } from './useColumnVisibility'

export function ColumnsMenu({
  open,
  onOpenChange,
  tagsHidden,
  lastSeenHidden,
  fieldColumns,
  metaFields,
  hiddenColumns,
  offscreenColumnCount = 0,
  reviewedPinned = false,
  healthAvailable = false,
  typeHidden = false,
  onToggle,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  tagsHidden: boolean
  lastSeenHidden: boolean
  /** The review tab forces the Reviewed column on, so its toggle is inert there. */
  reviewedPinned?: boolean
  fieldColumns: FieldDefinition[]
  metaFields: MetaFieldDefinition[]
  hiddenColumns: Set<string>
  /** Columns scrolled outside the table's horizontal viewport right now. */
  offscreenColumnCount?: number
  /** The Health column exists on the main plan only (F15, #268). */
  healthAvailable?: boolean
  /** The Type column is dropped while an event type is the active filter. */
  typeHidden?: boolean
  onToggle: (key: string) => void
}) {
  // The tags and last-seen columns arrive as their own props; every other
  // built-in column is keyed in `hiddenColumns`.
  const isHidden = (key: string) => {
    if (key === 'tags') return tagsHidden
    if (key === LAST_SEEN_COL_KEY) return lastSeenHidden
    // Not merely a toggle state: on the review tab the column is forced on, so
    // it is neither hidden nor counted as hidden.
    if (key === 'reviewed') return hiddenColumns.has(key) && !reviewedPinned
    if (key === HEALTH_COL_KEY) return healthAvailable && hiddenColumns.has(key)
    return hiddenColumns.has(key)
  }
  const builtIns = EVENT_COLUMNS.filter(
    (c) => (!c.mainPlanOnly || healthAvailable) && !(c.key === 'type' && typeHidden),
  )
  const totalHidden =
    builtIns.filter((c) => !c.pinned && isHidden(c.key)).length +
    fieldColumns.filter((f) => hiddenColumns.has(`f:${f.id}`)).length +
    metaFields.filter((mf) => hiddenColumns.has(`m:${mf.id}`)).length
  // Toggled-off is only half the story: at 1512px the table is ~1665px wide in
  // a ~902px pane, so 8 further columns are merely scrolled out of sight. The
  // chip used to say "3 hidden" while 11 of 17 were unreadable, and it is the
  // only signal that the table continues to the right.
  const badge = [
    totalHidden > 0 ? `${totalHidden} hidden` : null,
    offscreenColumnCount > 0 ? `${offscreenColumnCount} off-screen` : null,
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm">
          <LayoutGrid />
          <span className="max-sm:sr-only">Columns</span>
          {/* Not on a phone: the cards there have no columns to count, and
              "9 hidden · 1 off-screen" beside an icon read as noise. */}
          {badge && (
            <span
              className="ml-1 text-micro text-fg-tertiary max-md:hidden"
            >
              {badge}
            </span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-60 p-1.5">
        <div className="px-2 pb-1 pt-1.5 micro-label text-fg-tertiary">Toggle columns</div>
        {/* Capped: a project with many fields and meta fields would otherwise
            run the list past the viewport. */}
        <div role="group" aria-label="Toggle columns" className="max-h-[60vh] overflow-y-auto">
          {builtIns.map((c) => (
            <ColumnToggle
              key={c.key}
              label={c.label}
              pinned={c.pinned || (c.key === 'reviewed' && reviewedPinned)}
              checked={c.pinned ? true : !isHidden(c.key)}
              onChange={() => onToggle(c.key)}
            />
          ))}
          {fieldColumns.length > 0 && (
            <>
              <div
                className="px-2 pb-1 pt-2 micro-label text-fg-tertiary"
              >
                Fields
              </div>
              {fieldColumns.map((f) => (
                <ColumnToggle
                  key={f.id}
                  label={f.display_name}
                  pinned={false}
                  checked={!hiddenColumns.has(`f:${f.id}`)}
                  onChange={() => onToggle(`f:${f.id}`)}
                />
              ))}
            </>
          )}
          {metaFields.length > 0 && (
            <>
              <div
                className="px-2 pb-1 pt-2 micro-label text-fg-tertiary"
              >
                Meta
              </div>
              {metaFields.map((mf) => (
                <ColumnToggle
                  key={mf.id}
                  label={mf.display_name}
                  pinned={false}
                  checked={!hiddenColumns.has(`m:${mf.id}`)}
                  onChange={() => onToggle(`m:${mf.id}`)}
                />
              ))}
            </>
          )}
        </div>
      </PopoverContent>
    </Popover>
  )
}

function ColumnToggle({
  label,
  pinned,
  checked,
  onChange,
}: {
  label: string
  pinned: boolean
  checked: boolean
  onChange: () => void
}) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      disabled={pinned}
      onClick={onChange}
      className={cn(
        'flex w-full items-center gap-2 rounded-sm px-2 py-1 text-left text-body-sm hover:bg-[var(--surface-hover)] disabled:cursor-not-allowed',
        pinned ? 'text-fg-faint' : 'text-fg',
      )}
    >
      <span
        className={cn(
          'inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-sm border',
          checked ? 'border-accent-solid bg-accent-solid' : 'border-border-strong bg-transparent',
        )}
      >
        {checked && <Check className="size-3 text-accent-solid-fg" />}
      </span>
      <span className="flex-1 truncate">{label}</span>
      {pinned && <span className="micro-label text-fg-tertiary">pinned</span>}
    </button>
  )
}
