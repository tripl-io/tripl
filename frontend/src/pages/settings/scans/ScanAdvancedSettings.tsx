import { useState, type ReactNode } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'

/**
 * Every setting a first scan can leave at its default, folded under one
 * "Advanced" toggle so a new scan reads as source, table, preview. Nothing in
 * here changes a default; it only hides the questions. A value the save
 * refuses opens it, so the reason beside Create never names a hidden field.
 */
export function ScanAdvancedSettings({
  forceOpen,
  children,
}: {
  forceOpen: boolean
  children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const shown = open || forceOpen
  return (
    <div className="mb-5">
      <button
        type="button"
        aria-expanded={shown}
        aria-controls="scan-advanced-settings"
        className="flex items-center gap-1.5 text-body font-medium text-fg"
        onClick={() => setOpen(!shown)}
      >
        {shown ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
        Advanced
      </button>
      {!shown && (
        <p className="mt-1 text-body-sm text-fg-tertiary">
          Event names and grouping, app version, metrics, new events and limits. The defaults work for a first scan.
        </p>
      )}
      <div id="scan-advanced-settings" hidden={!shown} className="mt-3">
        {children}
      </div>
    </div>
  )
}
