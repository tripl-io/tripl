import type { DataSource, EventType, IntervalCode, ScanConfigPreview } from '@/types'
import type { ScanFormMode } from '../scanMode'
import type { NamingFixTarget } from '../scanDryRunWarnings'
import type { UseScanFormResult } from '../useScanForm'

// The manual/"no schedule" option is gone: a schedule is only ever asked for in
// Catalog + monitoring, where leaving it empty is the defect this form exists to
// prevent. Catalog only does not render the field at all.
export const INTERVAL_OPTIONS: { value: IntervalCode; label: string }[] = [
  { value: '15m', label: 'Every 15 min' },
  { value: '1h', label: 'Every hour' },
  { value: '6h', label: 'Every 6 hours' },
  { value: '1d', label: 'Every day' },
  { value: '1w', label: 'Every week' },
]

export const MODE_OPTIONS: {
  value: ScanFormMode
  label: string
  description: string
}[] = [
  {
    value: 'monitoring',
    label: 'Catalog + monitoring',
    description:
      'Adds events and fields to your tracking plan and records metric points, so anomalies and alerts can fire. Needs a time column and a schedule.',
  },
  {
    value: 'catalog',
    label: 'Catalog only',
    description:
      'Adds events and fields to your tracking plan when you run it. No schedule, so no metric points, no anomalies and no alerts.',
  },
]

export const PREVIEW_GATE_TEXT =
  "Load preview first — tripl needs your query's columns to offer choices here."

export const NO_LOOKBACK_WITHOUT_TIME_COLUMN =
  'Each run reads everything the base query returns. Pick a Time column to bound runs to a window.'

export interface SectionProps {
  form: UseScanFormResult
  slug: string
  dataSources: DataSource[]
  eventTypes: EventType[]
  // Configuration tab locks the data source (a scan can't change source); the
  // create page lets the user pick one.
  sourceLocked: boolean
  // Configuration tab for someone who may not edit it: the SQL is shown, not
  // editable, and the editor-only schema lookup behind autocomplete is skipped.
  readOnly?: boolean
}

export const NAMING_TOGGLE_ID = 'scan-naming-toggle'

/**
 * The preview's columns without the ones parsed as JSON: a parsed column is a
 * document, never a plain breakdown or drift value (its properties are).
 */
export function textFreeColumns(preview: ScanConfigPreview, parsed: readonly string[]) {
  return preview.columns.filter(column => !parsed.includes(column.name))
}

/**
 * Open "Event names and grouping" and put the reader on the control the dry
 * run's flood warning named: the fix sat in a collapsed section below, and
 * nothing pointed at it (#247).
 */
export function openNamingControl(target: NamingFixTarget) {
  const toggle = document.getElementById(NAMING_TOGGLE_ID)
  if (toggle?.getAttribute('aria-expanded') === 'false') toggle.click()
  requestAnimationFrame(() => {
    const control = target === 'format'
      ? document.getElementById('scan-event-name-format')
      : document.getElementById('scan-event-groups')
    control?.scrollIntoView({ block: 'center' })
    control?.focus()
  })
}
