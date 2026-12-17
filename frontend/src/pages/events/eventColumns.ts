import { EVENT_ATTRIBUTE_LABEL } from '@/lib/eventAttributes'
import { LAST_SEEN_COL_KEY, ROW_METRICS_LABEL } from './utils'
import { HEALTH_COL_KEY } from './useColumnVisibility'

/**
 * The events table's built-in columns, left to right as the table draws them.
 * The Columns menu renders from this list, so the menu reads in the table's own
 * order and a pinned column shows as a pinned row instead of a footnote. A new
 * built-in column goes here and in EventsTable's header at the same position.
 * `key` is the persisted visibility key (`monitor` keeps its old name so saved
 * preferences survive the "Signal" rename).
 */
export type EventColumnDef = {
  key: string
  label: string
  /** Cannot be hidden (the table needs it to stay readable). */
  pinned?: boolean
  /** Only on the main plan (F15, #268). */
  mainPlanOnly?: boolean
  /** One sentence, shown from a focusable tip in the header. */
  help?: string
}

export const DELTA_HEAD_HELP =
  'Change in volume versus the previous 24-hour window. A dotted underline marks a window the collected series does not fully cover; hover the value for what it does cover.'

export const EVENT_COLUMNS: readonly EventColumnDef[] = [
  { key: 'event', label: 'Event', pinned: true },
  {
    key: 'monitor',
    label: 'Signal',
    help: 'Open signal on this event: a spike or drop tripl detected in its volume.',
  },
  {
    key: HEALTH_COL_KEY,
    label: 'Health',
    mainPlanOnly: true,
    help: 'Health score, 0 to 100, of the event on the main plan. Open a badge for its breakdown.',
  },
  {
    key: 'volume',
    label: ROW_METRICS_LABEL,
    pinned: true,
    help: `Event volume over the last ${ROW_METRICS_LABEL} (rolling), with sparkline.`,
  },
  { key: 'delta', label: 'Δ · 24h', help: DELTA_HEAD_HELP },
  { key: LAST_SEEN_COL_KEY, label: 'Last seen' },
  { key: 'status', label: EVENT_ATTRIBUTE_LABEL.status },
  { key: 'type', label: 'Type', pinned: true },
  { key: 'reviewed', label: EVENT_ATTRIBUTE_LABEL.reviewed },
  { key: 'tags', label: EVENT_ATTRIBUTE_LABEL.tags },
  { key: 'owner', label: EVENT_ATTRIBUTE_LABEL.owner_id },
]

export function eventColumn(key: string): EventColumnDef {
  const col = EVENT_COLUMNS.find((c) => c.key === key)
  if (!col) throw new Error(`Unknown events column: ${key}`)
  return col
}
