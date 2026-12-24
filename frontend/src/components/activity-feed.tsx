import {
  AlertTriangle,
  Archive,
  Bell,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleDot,
  Eye,
  Pencil,
  Plus,
  TrendingUp,
  type LucideIcon,
} from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useNow } from '@/hooks/useNow'
import { formatRelativeTime } from '@/lib/datetime'
import { withActiveOrg } from '@/lib/navigation'
import { friendlyScanError } from '@/lib/scanError'
import type {
  ActivityAction,
  ActivityItem,
  ActivityItemSeverity,
  ActivityItemType,
} from '@/types'

/**
 * The activity feed's rows, shared by the activity rail and the Overview's
 * "Recent activity" card.
 *
 * The card used to keep its own copy of the row, and the two drifted: the copy
 * put one check mark on every event kind (#238), printed a scan-generated
 * event by its raw `key=value` signature, sent an alert row to the bare
 * Alerting page instead of its delivery, and never collapsed a scan's burst —
 * while the rail printed a failed scan's raw error that the card had hidden.
 * The card steps aside while the rail sits beside it, so the same feed looked
 * different depending on whether the rail was open.
 */

/**
 * `rail`: the narrow activity rail — text wraps, the time sits under it and a
 * severity edge marks the left side.
 * `panel`: a row in a page card — one line each for title and detail, cut
 * with the full text on hover, and the time at the right.
 */
export type ActivityFeedVariant = 'rail' | 'panel'

/** Names a row's project on the workspace feed, where rows mix projects. */
export type ProjectNamer = (projectSlug: string) => string

// One scan implements every discovered event in a single pass, so each of those
// items shares the scan's completion timestamp and lands as a burst of
// near-identical rows. Collapse a run of same-type items that arrived within
// this window into one expandable summary instead of flooding the feed.
const BURST_WINDOW_MS = 2 * 60_000
// Runs smaller than this read fine expanded; only collapse a genuine flood.
const MIN_BURST = 3
// How many item names to preview on a collapsed summary row before "+N more".
const PREVIEW_NAMES = 3

const KIND_ICON: Record<ActivityItemType, LucideIcon> = {
  anomaly: AlertTriangle,
  scan: TrendingUp,
  alert: Bell,
  event: CircleDot,
}

type RowIcon = { icon: LucideIcon; tone?: string }  // tone: a text-* class

// Rows are told apart by what happened. One check mark for every event kind
// made "Event needs review" and "Event archived" read as done (#238). Types
// without an entry here use their kind glyph.
const ACTION_ICON: Partial<Record<ActivityAction, RowIcon>> = {
  implemented: { icon: CheckCircle2, tone: 'text-success' },
  needs_review: { icon: Eye, tone: 'text-warning' },
  archived: { icon: Archive },
  updated: { icon: Pencil },
  added: { icon: Plus },
  seen_in_data: { icon: CircleDot },
}

function rowIcon(item: ActivityItem): RowIcon {
  return ACTION_ICON[item.action] ?? { icon: KIND_ICON[item.type] }
}

// The noun a collapsed burst counts. A `scan` item is one scan RUN, not one
// scan, so three completed runs of one nightly scan must read "3 runs
// completed" — "3 scans completed" claimed the project had three scans.
// The title stem already carries the scan noun ("Scan completed").
const TYPE_PLURAL: Record<ActivityItemType, string> = {
  anomaly: 'anomalies',
  scan: 'runs',
  alert: 'alerts',
  event: 'events',
}

const SEVERITY_RANK: Record<ActivityItemSeverity, number> = {
  high: 2,
  medium: 1,
  low: 0,
}

/** Text colour for a severity glyph; low severity keeps the row's own tone. */
function severityText(sev: ActivityItemSeverity): string | undefined {
  return sev === 'high' ? 'text-danger' : sev === 'medium' ? 'text-warning' : undefined
}

/** The rail's left edge: coloured for a high or medium item only. */
function severityEdge(sev: ActivityItemSeverity): string {
  return sev === 'high'
    ? 'border-l-2 border-l-danger'
    : sev === 'medium'
      ? 'border-l-2 border-l-warning'
      : 'border-l-2 border-l-transparent'
}

function itemName(item: ActivityItem): string {
  return displayName(item.subject)
}

/**
 * A scan-generated event is named by its key/value signature
 * ("event_name=Home Screen View | screen_name=Home"). A preview reads the
 * values, "Home Screen View · Home", not the raw keys (#238).
 */
function displayName(name: string): string {
  const parts = name.split('|').map((part) => part.trim())
  if (parts.length === 0 || !parts.every((part) => /^[\w.-]+=/.test(part))) return name
  return parts.map((part) => part.slice(part.indexOf('=') + 1).trim()).filter(Boolean).join(' · ')
}

/** The row title with a scan signature shown by its values (see displayName). */
function rowTitle(item: ActivityItem): string {
  const sep = item.title.indexOf(': ')
  if (sep === -1) return item.title
  return `${item.title.slice(0, sep)}: ${displayName(item.title.slice(sep + 2))}`
}

// A failed run's detail is the scan job's stored error. Workers write a safe
// "Scan failed: …" sentence, but older runs and genuinely raw strings carry
// host/port/ORM internals, so the row shows the friendly form (H3).
function rowDetail(item: ActivityItem): string {
  if (item.type === 'scan' && item.action === 'failed') {
    return friendlyScanError(item.detail).message
  }
  return item.detail
}

function burstKey(item: ActivityItem): string {
  // An anomaly's title carries its direction ("Spike on X" / "Drop on X"), so
  // only repeats of the same scope and direction collapse.
  if (item.type === 'anomaly') return `${item.type}::${item.title}`
  return `${item.type}::${item.action}`
}

function withinWindow(a: string, b: string): boolean {
  const ta = Date.parse(a)
  const tb = Date.parse(b)
  if (Number.isNaN(ta) || Number.isNaN(tb)) return false
  return Math.abs(ta - tb) <= BURST_WINDOW_MS
}

// A scan that repeats the same outcome run after run ("Scan completed: nightly"
// with the same detail) is one row, however far apart the runs are.
function isRepeatOf(head: ActivityItem, item: ActivityItem): boolean {
  return (
    item.type === 'scan' &&
    item.action === head.action &&
    item.subject === head.subject &&
    item.detail === head.detail
  )
}

// A burst always holds at least one item, so its head is always present.
type Burst = [ActivityItem, ...ActivityItem[]]

type FeedEntry =
  | { kind: 'single'; item: ActivityItem }
  | { kind: 'group'; id: string; items: Burst }

// Collapse consecutive same-type items that arrived in one burst (same scan /
// tight time window) into a single expandable group; everything else stays a
// standalone row. The feed is already newest-first, so a burst is contiguous.
// A group's id is its row's React key, which holds whether it is open. `previous`
// is the feed as last shown: a group keeps the id any of its members had there,
// so new items arriving (and old ones dropping off a capped feed) do not
// remount it.
function buildFeed(items: readonly ActivityItem[], previous: readonly FeedEntry[]): FeedEntry[] {
  const known = new Map<string, string>()
  for (const entry of previous) {
    if (entry.kind === 'group') {
      for (const item of entry.items) known.set(item.id, entry.id)
    }
  }
  const taken = new Set<string>()
  const groupId = (run: Burst): string => {
    let id =
      run.map((item) => known.get(item.id)).find((old) => old !== undefined && !taken.has(old))
      ?? `group:${run[run.length - 1]?.id}`
    while (taken.has(id)) id += '+'
    taken.add(id)
    return id
  }
  const entries: FeedEntry[] = []
  const flush = (run: Burst) => {
    if (run.length >= MIN_BURST) {
      entries.push({ kind: 'group', id: groupId(run), items: run })
    } else {
      for (const item of run) entries.push({ kind: 'single', item })
    }
  }
  let run: Burst | null = null
  let prev: ActivityItem | null = null
  for (const item of items) {
    if (
      run &&
      prev &&
      burstKey(item) === burstKey(run[0]) &&
      (withinWindow(prev.occurred_at, item.occurred_at) || isRepeatOf(run[0], item))
    ) {
      run.push(item)
    } else {
      if (run) flush(run)
      run = [item]
    }
    prev = item
  }
  if (run) flush(run)
  return entries
}

// What a count of rows did, as the verb phrase after the noun: "6 events need
// review", "3 runs completed".
const BURST_PHRASE: Record<ActivityAction, string> = {
  detected: 'detected',
  pending: 'pending',
  running: 'running',
  completed: 'completed',
  failed: 'failed',
  cancelled: 'cancelled',
  sent: 'sent',
  added: 'added',
  updated: 'updated',
  implemented: 'implemented',
  needs_review: 'need review',
  archived: 'archived',
  seen_in_data: 'seen in data',
}

function groupSummary(items: Readonly<Burst>): string {
  const { type, action } = items[0]
  return `${items.length} ${TYPE_PLURAL[type]} ${BURST_PHRASE[action]}`
}

function groupPreview(items: readonly ActivityItem[]): string {
  const names = items.map(itemName)
  const shown = names.slice(0, PREVIEW_NAMES)
  const extra = names.length - shown.length
  return extra > 0 ? `${shown.join(', ')} +${extra} more` : shown.join(', ')
}

function groupSeverity(items: readonly ActivityItem[]): ActivityItemSeverity {
  return items.reduce<ActivityItemSeverity>(
    (worst, item) =>
      SEVERITY_RANK[item.severity] > SEVERITY_RANK[worst] ? item.severity : worst,
    'low',
  )
}

const RAIL_ROW_CLASS =
  'flex gap-2.5 px-3.5 py-[9px] no-underline transition-colors hover:bg-surface-hover text-inherit'
const PANEL_ROW_CLASS =
  'flex min-h-(--row-h) items-start gap-2.5 py-2 no-underline transition-colors hover:bg-surface-hover text-inherit'

interface RowContext {
  now: number
  projectName?: ProjectNamer
  variant: ActivityFeedVariant
}

/**
 * The feed, newest first, with each scan's burst collapsed into one
 * expandable row. Owns the clock its relative times count from, so "just now"
 * keeps moving while nothing refetches — with the live stream up the feed
 * never polls.
 */
export function ActivityFeed({
  items,
  projectName,
  variant = 'rail',
}: {
  items: readonly ActivityItem[]
  /** Set on the workspace feed, where rows come from several projects. */
  projectName?: ProjectNamer
  variant?: ActivityFeedVariant
}) {
  const now = useNow(60_000)
  const context: RowContext = { now, projectName, variant }
  const [feed, setFeed] = useState(() => ({ items, entries: buildFeed(items, []) }))
  if (feed.items !== items) setFeed({ items, entries: buildFeed(items, feed.entries) })
  return (
    <>
      {feed.entries.map((entry) =>
        entry.kind === 'group' ? (
          <ActivityGroupRow key={entry.id} items={entry.items} {...context} />
        ) : (
          <ActivityRow key={entry.item.id} item={entry.item} {...context} />
        ),
      )}
    </>
  )
}

/** The kind (or event action) glyph a row leads with, in its severity colour. */
function KindIcon({ item, severity }: { item: ActivityItem; severity: ActivityItemSeverity }) {
  const { icon: Icon, tone } = rowIcon(item)
  return (
    <div
      className={`mt-px flex size-[22px] shrink-0 items-center justify-center rounded-sm bg-surface ${severityText(severity) ?? tone ?? 'text-fg-muted'}`}
    >
      <Icon className="size-3" aria-hidden="true" />
    </div>
  )
}

/** When it happened, and on the workspace feed in which project. */
function RowWhen({
  occurredAt,
  projectSlug,
  now,
  projectName,
  variant,
}: RowContext & { occurredAt: string; projectSlug: string }) {
  const project = projectName ? (
    <span className="text-fg-tertiary">{` · ${projectName(projectSlug)}`}</span>
  ) : null
  if (variant === 'panel') {
    return (
      <span className="tnum shrink-0 text-micro text-fg-tertiary">
        {formatRelativeTime(occurredAt, now)}
        {project}
      </span>
    )
  }
  // Sans, not mono: a relative time is prose, not an identifier.
  return (
    <div className="mt-[3px] text-caption font-medium text-fg-secondary">
      {formatRelativeTime(occurredAt, now)}
      {project}
    </div>
  )
}

function ActivityRow({ item, ...context }: RowContext & { item: ActivityItem }) {
  const panel = context.variant === 'panel'
  const title = rowTitle(item)
  const detail = rowDetail(item)
  const when = <RowWhen occurredAt={item.occurred_at} projectSlug={item.project_slug} {...context} />
  const content = (
    <>
      <KindIcon item={item} severity={item.severity} />
      <div className="min-w-0 flex-1">
        <div
          className={`${panel ? 'truncate ' : ''}text-body-sm font-medium leading-[1.35]`}
          title={panel ? title : undefined}
        >
          {title}
        </div>
        <div
          className={`mt-0.5 ${panel ? 'truncate ' : ''}text-caption leading-[1.3] text-fg-tertiary`}
          title={panel ? detail : undefined}
        >
          {detail}
        </div>
        {item.next_step && (
          <div className="mt-0.5 text-caption font-medium leading-[1.3] text-accent">
            {item.next_step} <span aria-hidden="true">→</span>
          </div>
        )}
        {!panel && when}
      </div>
      {panel && when}
    </>
  )
  const className = panel ? PANEL_ROW_CLASS : `${RAIL_ROW_CLASS} ${severityEdge(item.severity)}`

  const targetPath = item.target_path ? withActiveOrg(item.target_path) : null

  if (targetPath) {
    return (
      <Link to={targetPath} className={className}>
        {content}
      </Link>
    )
  }

  return (
    <div className={className}>
      {content}
    </div>
  )
}

// A collapsed burst: one summary row that expands to reveal the individual
// items it stands in for.
function ActivityGroupRow({ items, ...context }: RowContext & { items: Burst }) {
  const [expanded, setExpanded] = useState(false)
  const panel = context.variant === 'panel'
  const first = items[0]
  const severity = groupSeverity(items)
  const preview = groupPreview(items)
  const Chevron = expanded ? ChevronDown : ChevronRight
  const when = <RowWhen occurredAt={first.occurred_at} projectSlug={first.project_slug} {...context} />

  return (
    <div>
      <button
        type="button"
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
        className={`${panel ? PANEL_ROW_CLASS : `${RAIL_ROW_CLASS} ${severityEdge(severity)}`} w-full text-left`}
      >
        <KindIcon item={first} severity={severity} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1 text-body-sm font-medium leading-[1.35]">
            <Chevron
              className="h-3 w-3 shrink-0 text-fg-secondary"
              aria-hidden="true"
            />
            <span className={panel ? 'truncate' : undefined}>{groupSummary(items)}</span>
          </div>
          {/* Wraps in the rail; cut in the panel with the full list on hover. */}
          <div
            className={`mt-0.5 ${panel ? 'truncate ' : ''}text-caption leading-[1.3] text-fg-tertiary`}
            title={panel ? preview : undefined}
          >
            {preview}
          </div>
          {!panel && when}
        </div>
        {panel && when}
      </button>
      {expanded && (
        <div className={panel ? 'divide-y border-t bg-surface border-border-subtle' : 'bg-surface'}>
          {items.map((item) => (
            <ActivityRow key={item.id} item={item} {...context} />
          ))}
        </div>
      )}
    </div>
  )
}
