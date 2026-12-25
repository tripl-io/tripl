import { useId } from 'react'
import { Rocket, Tag } from 'lucide-react'
import { Checkbox } from '@/components/ui/checkbox'
import { annotationSourceLabel, truncateAnnotationLabel } from '@/lib/chartAnnotations'
import { signalDirectionColor } from '@/lib/statusLexicon'
import { cn } from '@/lib/utils'
import type { ChartDataPoint, SnappedAnnotation } from './chartData'

/**
 * The label of a release or API marker (#256): a small source icon next to
 * the line, the muted label beside it, and a native tooltip naming the source.
 * With a URL the whole label is a link that opens in a new tab.
 */
// Exported for unit tests only.
export function AutomaticAnnotationLabel({
  x,
  y,
  anchor,
  annotation,
  iconOnly = false,
}: {
  x?: number
  y?: number
  /** `start` draws the label right of the line, `end` left of it. */
  anchor: 'start' | 'end'
  annotation: SnappedAnnotation
  /** Icon without the text, for a plot too narrow to hold two labels apart. */
  iconOnly?: boolean
}) {
  if (typeof x !== 'number' || typeof y !== 'number') return null
  const Icon = annotation.source === 'release' ? Tag : Rocket
  const iconSize = 10
  const gap = 3
  // The icon always sits against the line; the text runs away from it.
  const iconX = anchor === 'start' ? x : x - iconSize
  const textX = anchor === 'start' ? x + iconSize + gap : x - iconSize - gap
  const title = [
    `${annotationSourceLabel(annotation.source)}: ${annotation.label}`,
    annotation.description,
    annotation.url ? 'Opens in a new tab' : null,
  ].filter(Boolean).join(' — ')
  const content = (
    <>
      <title>{title}</title>
      <Icon
        x={iconX}
        y={y}
        width={iconSize}
        height={iconSize}
        color={annotation.color}
        aria-hidden="true"
        data-testid={`annotation-icon-${annotation.source}`}
      />
      {!iconOnly && (
        <text
          x={textX}
          y={y}
          textAnchor={anchor}
          dominantBaseline="hanging"
          fill={annotation.color}
          fontSize="var(--text-micro)"
        >
          {truncateAnnotationLabel(annotation.label)}
        </text>
      )}
    </>
  )
  if (!annotation.url) {
    return <g data-testid="automatic-annotation-label">{content}</g>
  }
  return (
    <a
      href={annotation.url}
      target="_blank"
      rel="noopener noreferrer"
      className="cursor-pointer"
      data-testid="automatic-annotation-label"
    >
      {content}
    </a>
  )
}

/**
 * Hides release and API markers on every chart at once (#256); the choice is
 * remembered. Shown only when the window has such a marker to hide.
 */
export function ShowReleasesToggle({
  checked,
  onCheckedChange,
  inline = false,
}: {
  checked: boolean
  onCheckedChange: (checked: boolean) => void
  inline?: boolean
}) {
  const id = useId()
  return (
    <div
      data-testid="show-releases-toggle"
      className={cn(
        'flex items-center gap-1.5 text-caption text-fg-tertiary',
        !inline && 'mt-2',
      )}
    >
      <Checkbox
        id={id}
        checked={checked}
        onCheckedChange={value => onCheckedChange(value === true)}
      />
      <label htmlFor={id} className="cursor-pointer select-none">
        Show releases
      </label>
    </div>
  )
}

/**
 * What each mark on a volume chart means, listing only the marks this
 * chart draws: "— Actual · - - Expected · ┃ Normal range (±4σ) · ▲ Anomaly".
 */
// Exported for unit tests only.
export function ChartLegend({
  color,
  expected,
  band,
  anomaly,
  partial,
  forecast,
  inline = false,
}: {
  color: string
  expected: boolean
  /** The sigma multiplier of the normal range, or null when none is drawn. */
  band: number | null
  anomaly: boolean
  partial: boolean
  forecast: boolean
  inline?: boolean
}) {
  return (
    <ul
      aria-label="Chart legend"
      data-testid="chart-legend"
      className={cn(
        'flex flex-wrap items-center gap-x-4 gap-y-1 text-caption text-fg-tertiary',
        !inline && 'mt-2',
      )}
    >
      <li className="inline-flex items-center gap-1.5">
        <LegendSwatch stroke={color} />
        Actual
      </li>
      {expected && (
        <li className="inline-flex items-center gap-1.5">
          <LegendSwatch stroke="var(--fg-subtle)" dash="3 3" />
          Expected
        </li>
      )}
      {band !== null && (
        <li className="inline-flex items-center gap-1.5">
          <svg aria-hidden="true" width="14" height="10" className="shrink-0">
            <line x1="7" y1="1" x2="7" y2="9" stroke="var(--fg-subtle)" strokeWidth="1.5" />
            <line x1="4" y1="1" x2="10" y2="1" stroke="var(--fg-subtle)" strokeWidth="1.5" />
            <line x1="4" y1="9" x2="10" y2="9" stroke="var(--fg-subtle)" strokeWidth="1.5" />
          </svg>
          Normal range (±{band}σ)
        </li>
      )}
      {anomaly && (
        <li className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className="text-danger">▲</span>
          Anomaly
        </li>
      )}
      {partial && (
        <li className="inline-flex items-center gap-1.5">
          <LegendSwatch stroke={color} dash="4 3" />
          Partial bucket
        </li>
      )}
      {forecast && (
        <li className="inline-flex items-center gap-1.5">
          <svg aria-hidden="true" width="14" height="10" className="shrink-0">
            <circle cx="7" cy="5" r="3" fill="var(--background)" stroke="var(--fg-subtle)" strokeWidth="1.5" />
          </svg>
          Forecast (next bucket)
        </li>
      )}
    </ul>
  )
}

function LegendSwatch({ stroke, dash }: { stroke: string; dash?: string }) {
  return (
    <svg aria-hidden="true" width="16" height="10" className="shrink-0">
      <line x1="1" y1="5" x2="15" y2="5" stroke={stroke} strokeWidth="2" strokeDasharray={dash} />
    </svg>
  )
}

/** The ink of an anomaly an expected window covers (F18): present, not alarming. */
const PLANNED_MARK_COLOR = 'var(--fg-subtle)'

/**
 * An anomaly's mark on the line: a triangle pointing the way it moved, in the
 * direction's colour — so a drop reads as a drop without colour, and a spike
 * and a drop are told apart at a glance. A plain dot, as before, when
 * the direction is unknown.
 */
// Exported for unit tests only — recharts never paints in jsdom.
export function AnomalyMark({
  cx,
  cy,
  direction,
  mini,
  planned = false,
}: {
  cx?: number
  cy?: number
  direction?: 'spike' | 'drop' | null
  mini: boolean
  /** Inside an expected window (F18): drawn in a muted ink, not a signal colour. */
  planned?: boolean
}) {
  if (cx === undefined || cy === undefined) return <></>
  const r = mini ? 3.5 : 5
  const strokeWidth = mini ? 1.5 : 2
  if (!direction) {
    return (
      <circle
        cx={cx}
        cy={cy}
        r={mini ? 3 : 4}
        fill={planned ? PLANNED_MARK_COLOR : 'var(--destructive)'}
        stroke="var(--background)"
        strokeWidth={strokeWidth}
        data-testid="anomaly-dot"
        data-planned={planned || undefined}
      />
    )
  }
  const tip = direction === 'spike' ? cy - r : cy + r
  const base = direction === 'spike' ? cy + r * 0.7 : cy - r * 0.7
  return (
    <polygon
      points={`${cx},${tip} ${cx - r},${base} ${cx + r},${base}`}
      fill={planned ? PLANNED_MARK_COLOR : signalDirectionColor(direction)}
      stroke="var(--background)"
      strokeWidth={strokeWidth}
      strokeLinejoin="round"
      data-testid="anomaly-dot"
      data-direction={direction}
      data-planned={planned || undefined}
    />
  )
}

export type AnomalyBarProps = {
  x?: number
  y?: number
  width?: number
  height?: number
  payload?: ChartDataPoint
}

export function AnomalyBar({
  x,
  y,
  width,
  height,
  payload,
  chartColor,
}: AnomalyBarProps & { chartColor: string }) {
  if (x === undefined || y === undefined || width === undefined || height === undefined) {
    return <g />
  }
  if (!payload?.is_anomaly) {
    const partial = Boolean(payload?.partial_from || payload?.partial_through)
    return (
      <rect
        x={x}
        y={y}
        width={width}
        height={height}
        fill={chartColor}
        fillOpacity={partial ? 0.35 : undefined}
        stroke={partial ? chartColor : undefined}
        strokeDasharray={partial ? '3 2' : undefined}
        rx={2}
        ry={2}
      />
    )
  }
  // Fill AND an outline in the direction's colour: a changed fill alone was the
  // only cue, and at a bar's width a red and an amber fill are hard to tell
  // apart from the series colour.
  const tone = payload.planned_event_id
    ? PLANNED_MARK_COLOR
    : payload.anomaly_direction
      ? signalDirectionColor(payload.anomaly_direction)
      : 'var(--destructive)'
  return (
    <rect
      x={x}
      y={y}
      width={width}
      height={height}
      fill={tone}
      fillOpacity={0.55}
      stroke={tone}
      strokeWidth={2}
      rx={2}
      ry={2}
      data-testid="anomaly-bar"
      data-direction={payload.anomaly_direction ?? undefined}
    />
  )
}
