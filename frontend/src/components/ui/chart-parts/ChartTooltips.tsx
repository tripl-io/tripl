import {
  formatSeriesValue,
  formatTooltipLabel,
  isSubDayGranularity,
  type SeriesNoun,
} from '@/components/ui/chart-format'
import { formatDateTime, formatUtcOffset } from '@/lib/datetime'
import { formatNumber } from '@/lib/format'
import type { MetricsGranularity } from '@/lib/metrics'
import { ratioDelta } from '@/lib/percentDelta'
import { verdictLabel } from '@/lib/signalVerdict'
import { signalDirectionColor } from '@/lib/statusLexicon'
import type { EventMetricPoint, SignalVerdictInfo } from '@/types'
import type { ChartDataPoint } from './chartData'

/**
 * The anomaly line of a tooltip: which way it moved and how far. The
 * dot was the only mark, in one red for spikes and drops alike, and hovering it
 * said nothing the plain line did not.
 */
function AnomalyTooltipLine({
  direction,
  zScore,
  prefix = 'Anomaly',
}: {
  direction?: 'spike' | 'drop' | null
  zScore?: number | null
  prefix?: string
}) {
  const z = zScore != null && Number.isFinite(zScore) ? ` (z=${zScore.toFixed(1)})` : ''
  return (
    <p
      className="text-body-sm font-medium"
      style={{ color: direction ? signalDirectionColor(direction) : 'var(--danger)' }}
    >
      {prefix}: {direction ?? 'flagged'}{z}
    </p>
  )
}

// Exported for unit tests only — recharts never paints its tooltip in jsdom.
export function CustomTooltip({
  active,
  payload,
  label,
  granularity,
  seriesLabel,
  valueFormatter: axisFormatter,
  tooltipFormatter,
}: {
  active?: boolean
  payload?: Array<{ value: number; dataKey?: string; payload: ChartDataPoint }>
  label?: string | number
  granularity: MetricsGranularity
  seriesLabel: SeriesNoun
  valueFormatter?: (value: number) => string
  tooltipFormatter?: (value: number) => string
  /**
   * Accepted for callers; the tooltip no longer prints "±Nσ band".
   * The legend names the band's width instead.
   */
  sigmaThreshold?: number
}) {
  const point = payload?.[0]?.payload
  if (!active || !point) return null
  const valueFormatter = tooltipFormatter ?? axisFormatter
  const heading = formatTooltipHeading(String(label ?? ''), granularity)

  if (point.is_forecast && point.forecast_expected != null) {
    return (
      <div className="rounded-card border border-dashed bg-popover text-popover-foreground px-3 py-2 shadow-md">
        <p className="text-body-sm text-fg-tertiary">{heading} · forecast</p>
        <p className="text-body font-semibold">
          ~{valueFormatter
            ? valueFormatter(point.forecast_expected)
            : formatSeriesValue(Math.round(point.forecast_expected), seriesLabel)}
        </p>
        {point.forecast_band && (
          <p className="text-body-sm text-fg-tertiary">
            Likely {formatValueRange(point.forecast_band, valueFormatter)}
          </p>
        )}
      </div>
    )
  }

  // A padding bucket out at the window's edge: no value, not zero.
  if (point.count == null && point.expected_count == null) {
    return (
      <div className="rounded-card border bg-popover text-popover-foreground px-3 py-2 shadow-md">
        <p className="text-body-sm text-fg-tertiary">{heading}</p>
        <p className="text-body-sm text-fg-tertiary">No data for this bucket</p>
      </div>
    )
  }

  const expectedCount = point.expected_count
  const count = point.count ?? 0
  // A flagged value that rounds onto its own band edge ("37, normal 27–37")
  // read as inside the band; one more decimal separates them.
  const extraDigit = !valueFormatter && point.band != null
    && point.band.some(edge => Math.round(edge) === Math.round(count) && edge !== count)
  const formatPlain = (value: number) =>
    extraDigit
      ? formatNumber(Math.round(value * 10) / 10)
      : formatNumber(Math.round(value))
  const formatSecondary = (value: number) => (valueFormatter ? valueFormatter(value) : formatPlain(value))
  const partialNote = partialBucketNote(point, granularity)

  // Three lines at most: the bucket, the value, what was expected with
  // its normal range, and for a flagged bucket which way and how far.
  return (
    <div className="rounded-card border bg-popover text-popover-foreground px-3 py-2 shadow-md">
      <p className="text-body-sm text-fg-tertiary">{heading}</p>
      <p className="text-body font-semibold">
        {valueFormatter ? valueFormatter(count) : formatSeriesValue(count, seriesLabel)}
      </p>
      {expectedCount !== null && (
        <p className="text-body-sm text-fg-tertiary">
          Expected {formatSecondary(expectedCount)}
          {point.band && ` (normal ${formatValueRange(point.band, valueFormatter ?? formatPlain)})`}
        </p>
      )}
      {point.is_anomaly && (
        <AnomalyEffectLine
          direction={point.anomaly_direction}
          actual={count}
          expected={expectedCount}
          zScore={point.z_score}
        />
      )}
      {point.is_anomaly && point.verdict && <VerdictTooltipLine verdict={point.verdict} />}
      {point.is_anomaly && point.planned_note && (
        <p className="text-body-sm text-fg-tertiary" data-testid="planned-tooltip-line">
          {point.planned_note}
        </p>
      )}
      {!point.is_anomaly && point.unflagged_reason && (
        <p className="max-w-[16rem] text-body-sm text-fg-tertiary" data-testid="unflagged-tooltip-line">
          {UNFLAGGED_REASON_NOTES[point.unflagged_reason]}
        </p>
      )}
      {partialNote && <p className="text-body-sm text-fg-tertiary">{partialNote}</p>}
    </div>
  )
}

/**
 * Why an unflagged bucket outside its band raised nothing. The detector skips
 * these on a sparse, bursty series, whose history says the bucket is ordinary.
 */
const UNFLAGGED_REASON_NOTES: Record<NonNullable<EventMetricPoint['unflagged_reason']>, string> = {
  sparse_low: 'Not flagged: this series is often empty, so a low value is ordinary for it',
  usual_burst: 'Not flagged: no larger than the bursts this series usually sends',
}

/** Past this many characters a verdict note is cut short in the tooltip. */
const TOOLTIP_NOTE_MAX = 80

/**
 * What somebody decided the flagged bucket was (#254): "Verdict: Expected ·
 * campaign", its note beneath, cut short — the Signal card has it whole.
 */
function VerdictTooltipLine({ verdict }: { verdict: SignalVerdictInfo }) {
  const note = verdict.note?.trim()
  return (
    <>
      <p className="text-body-sm font-medium text-fg-secondary">Verdict: {verdictLabel(verdict)}</p>
      {note && (
        <p className="max-w-[16rem] text-body-sm text-fg-tertiary">
          {note.length > TOOLTIP_NOTE_MAX ? `${note.slice(0, TOOLTIP_NOTE_MAX)}…` : note}
        </p>
      )}
    </>
  )
}

/**
 * The tooltip's bucket label. A sub-day bucket is an instant in the viewer's
 * zone, so it names the zone ("Sep 22, 06:00 PM UTC+3"); calendar
 * buckets are UTC days and keep the plain label.
 */
function formatTooltipHeading(bucket: string, granularity: MetricsGranularity): string {
  const text = formatTooltipLabel(bucket, granularity)
  if (!isSubDayGranularity(granularity)) return text
  const date = new Date(bucket)
  if (Number.isNaN(date.getTime())) return text
  return `${text} ${formatUtcOffset(date)}`
}

/** "27–37" with the unit once, at the end: "3–7%", not "3%–7%". */
function formatValueRange(
  [low, high]: [number, number],
  format: ((value: number) => string) | undefined,
): string {
  const fmt = format ?? ((value: number) => formatNumber(Math.round(value)))
  const lowText = fmt(low)
  const highText = fmt(high)
  const suffix = /[^\d]*$/.exec(highText)?.[0] ?? ''
  const trimmedLow = suffix && lowText.endsWith(suffix) ? lowText.slice(0, -suffix.length) : lowText
  return `${trimmedLow}–${highText}`
}

const PARTIAL_BUCKET_NOUN: Record<MetricsGranularity, string> = {
  '15min': '15 minutes',
  hour: 'hour',
  '6h': '6 hours',
  day: 'day',
  week: 'week',
  month: 'month',
}

function partialBucketNote(point: ChartDataPoint, granularity: MetricsGranularity): string | null {
  const noun = PARTIAL_BUCKET_NOUN[granularity]
  if (point.partial_through) return `Partial ${noun}: data through ${formatDateTime(point.partial_through)}`
  if (point.partial_from) return `Partial ${noun}: data from ${formatDateTime(point.partial_from)}`
  return null
}

/**
 * A flagged bucket in words: which way it moved and by how much against the
 * expectation ("▲ Spike, +16% above expected"), not a z-score.
 * The z-score stays only when there is no expectation to compare against.
 */
function AnomalyEffectLine({
  direction,
  actual,
  expected,
  zScore,
}: {
  direction?: 'spike' | 'drop' | null
  actual: number
  expected: number | null
  zScore?: number | null
}) {
  const glyph = direction === 'drop' ? '▼' : direction === 'spike' ? '▲' : '●'
  const word = direction === 'drop' ? 'Drop' : direction === 'spike' ? 'Spike' : 'Anomaly'
  const delta = expected === null ? null : ratioDelta(actual, expected)
  let detail = ''
  if (direction === 'drop' && actual === 0) {
    detail = ' to zero'
  } else if (delta !== null) {
    detail = delta >= 0
      ? `, +${Math.round(delta)}% above expected`
      : `, ${Math.abs(Math.round(delta))}% below expected`
  } else if (zScore != null && Number.isFinite(zScore)) {
    detail = ` (z=${zScore.toFixed(1)})`
  }
  return (
    <p
      className="text-body-sm font-medium"
      style={{ color: direction ? signalDirectionColor(direction) : 'var(--danger)' }}
    >
      <span aria-hidden="true">{glyph} </span>
      {word}
      {detail}
    </p>
  )
}

// Exported for unit tests only — recharts never paints its tooltip in jsdom
// (mirrors CustomTooltip above).
export function MultiSeriesTooltip({
  active,
  payload,
  label,
  granularity,
  seriesLabel,
  valueFormatter: axisFormatter,
  tooltipFormatter,
}: {
  active?: boolean
  payload?: Array<{
    value: number
    dataKey?: string
    color?: string
    name?: string
    payload?: Record<string, unknown>
  }>
  label?: string | number
  granularity: MetricsGranularity
  seriesLabel: SeriesNoun
  valueFormatter?: (value: number) => string
  tooltipFormatter?: (value: number) => string
}) {
  const valueFormatter = tooltipFormatter ?? axisFormatter
  if (!active || !payload?.length) return null
  const visiblePayload = payload.filter(item => typeof item.value === 'number')
  if (!visiblePayload.length) return null

  return (
    <div className="max-w-xs rounded-card border bg-popover text-popover-foreground px-3 py-2 shadow-md">
      <p className="text-body-sm text-fg-tertiary">{formatTooltipLabel(String(label ?? ''), granularity)}</p>
      <div className="mt-1 space-y-1">
        {visiblePayload.map(item => (
          <div key={item.dataKey} className="flex items-center justify-between gap-4 text-body-sm">
            <span className="flex min-w-0 items-center gap-1">
              <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: item.color }} />
              <span className="truncate">{item.name}</span>
            </span>
            <span className="font-medium">
              {valueFormatter
                ? valueFormatter(Number(item.value))
                : formatSeriesValue(Number(item.value), seriesLabel)}
            </span>
          </div>
        ))}
      </div>
      {visiblePayload.map(item => {
        const row = item.payload
        if (!item.dataKey || !row?.[`${item.dataKey}__anomaly`]) return null
        const direction = row[`${item.dataKey}__direction`]
        const zScore = row[`${item.dataKey}__z`]
        return (
          <AnomalyTooltipLine
            key={`${item.dataKey}-anomaly`}
            prefix={`${item.name ?? 'Series'} anomaly`}
            direction={direction === 'spike' || direction === 'drop' ? direction : null}
            zScore={typeof zScore === 'number' ? zScore : null}
          />
        )
      })}
    </div>
  )
}
