import { SERIES_COLORS } from '@/components/ui/chart-format'
import type { MetricsGranularity } from '@/lib/metrics'
import type {
  ChartAnnotation,
  ChartAnnotationSource,
  EventMetricPoint,
  ForecastPoint,
  PlannedEvent,
  SignalVerdictInfo,
} from '@/types'
import { plannedEventExpectation } from '@/lib/plannedEvents'
import { annotationMarkerColor, safeAnnotationUrl } from '@/lib/chartAnnotations'
import { windowPaddingBuckets } from '@/components/ui/chart-window'

/**
 * The default colour of a single-series chart: the first categorical
 * slot, a fixed hue that does not follow the user's accent. "Volume over time"
 * used to be drawn in the accent on one page, teal on another and violet on a
 * third. Anomalies are marked with danger dots and bands, never by recolouring
 * the line, so pass `color` only for a series that means something else.
 */
export const SINGLE_SERIES_COLOR = SERIES_COLORS[0]

export interface PartialWindow {
  first?: string
  last?: string
}

export function collectChartYValues(data: ChartDataPoint[]): number[] {
  const values: number[] = []
  for (const point of data) {
    if (point.count != null) values.push(point.count)
    if (point.expected_count != null) values.push(point.expected_count)
    if (point.band) values.push(point.band[0], point.band[1])
    if (point.forecast_expected != null) values.push(point.forecast_expected)
    if (point.forecast_band) values.push(point.forecast_band[0], point.forecast_band[1])
  }
  return values
}

export function collectMultiSeriesYValues(
  rows: Array<Record<string, string | number | boolean>>,
): number[] {
  const values: number[] = []
  for (const row of rows) {
    for (const value of Object.values(row)) {
      if (typeof value === 'number') values.push(value)
    }
  }
  return values
}

// Fallback confidence-band multiplier when the series response does not carry a
// `sigma_threshold` (e.g. older payloads). The band is drawn as
// `expected ± sigma_threshold * effective_stddev` using the STORED effective
// stddev the backend serves in `stddev`, so "outside the band" == "flagged".
// 4.0 is the detector's own default, `ProjectAnomalySettings.sigma_threshold`
// (models/project_anomaly_settings.py). It is a PROJECT setting, not a
// scan-config one — the scan-config copy has no reader left in the backend.
// This was 3.0 with a comment claiming the scan-config default, wrong on both
// counts, so a payload without a threshold drew a band a quarter too narrow and
// made unflagged buckets look flagged.
//
// Every scope now serves a real per-scope sigma (event, event-type and
// project-total, events-total and the catalog
// metric, the last threaded through `adaptMetricSeries`), so this
// constant only covers a payload that predates the field.
export const DEFAULT_SIGMA_THRESHOLD = 4

export interface ChartDataPoint {
  bucket: string
  count: number | null
  expected_count: number | null
  stddev: number | null
  is_anomaly?: boolean
  anomaly_direction?: 'spike' | 'drop' | null
  z_score?: number | null
  /** The verdict on this flagged bucket's signal (#254), shown in the tooltip. */
  verdict?: SignalVerdictInfo | null
  /** The planned event that expected this flagged bucket (F18). */
  planned_event_id?: string | null
  /** That event's label and expectation, for the tooltip; set by the chart. */
  planned_note?: string
  /**
   * Why a bucket outside its band was deliberately not flagged: the series is
   * sparse and bursty, and its own history calls this bucket ordinary.
   */
  unflagged_reason?: EventMetricPoint['unflagged_reason']
  band?: [number, number]
  /** `band` as offsets from `expected_count`, the shape ErrorBar reads. */
  expected_error?: [number, number]
  forecast_expected?: number
  forecast_band?: [number, number]
  forecast_error?: [number, number]
  is_forecast?: boolean
  /** The value drawn solid; null on a partial bucket. */
  solid_count?: number | null
  /** The dashed stub into a partial bucket: the partial point and its neighbour. */
  partial_count?: number | null
  partial_from?: string
  partial_through?: string
}

/**
 * Below this many points a line is drawn straight between the measurements,
 * with a small dot on each: monotone smoothing over a handful of daily or
 * weekly buckets invented a trend between them and hid where the real points
 * were.
 */
const SMOOTH_MIN_POINTS = 60
export const POINT_DOTS_MAX_POINTS = 30

export type CurveType = 'linear' | 'monotone'

export function curveFor(pointCount: number): CurveType {
  return pointCount > SMOOTH_MIN_POINTS ? 'monotone' : 'linear'
}

/** Flag the partial first/last buckets and split the series around them. */
function markPartialBuckets(points: ChartDataPoint[], partial: PartialWindow) {
  for (const point of points) point.solid_count = point.count
  const first = points[0]
  const last = points[points.length - 1]
  if (partial.first && first) {
    first.partial_from = partial.first
    first.solid_count = null
    first.partial_count = first.count
    const next = points[1]
    if (next) next.partial_count = next.count
  }
  if (partial.last && last) {
    last.partial_through = partial.last
    last.solid_count = null
    last.partial_count = last.count
    const previous = points[points.length - 2]
    if (previous) previous.partial_count = previous.count
  }
}

/**
 * The expected value and stddev a bucket's band is drawn from.
 * A flagged bucket uses its anomaly row's (`expected_count`/`stddev`): a trend
 * row's expectation is not the per-bucket one. Every other scored bucket uses
 * the baseline the detector stored for it; an unscored bucket has none.
 */
function bandSource(point: EventMetricPoint): [number, number] | null {
  if (point.expected_count != null && point.stddev != null) {
    return [point.expected_count, point.stddev]
  }
  if (point.baseline_expected != null && point.baseline_stddev != null) {
    return [point.baseline_expected, point.baseline_stddev]
  }
  return null
}

/**
 * Whether the expected-value line paints a hollow point on this row: exactly
 * where it carries the normal-range whisker (a flagged bucket, or one whose
 * neighbours have no band), so the whisker is never a bare error bar and a run
 * of scored buckets stays a plain dashed line.
 */
export function hasExpectedDot(point: ChartDataPoint | undefined): boolean {
  return point?.expected_count != null && point.expected_error != null
}

// Exported for unit tests only — recharts never paints in jsdom, so the band
// geometry is verified on the pure builder.
export function buildChartData(
  data: EventMetricPoint[],
  forecast: ForecastPoint[] = [],
  sigmaThreshold: number = DEFAULT_SIGMA_THRESHOLD,
  nonNegative = false,
  partial?: PartialWindow,
): ChartDataPoint[] {
  // Robust to a missing/invalid served threshold: fall back to the default.
  const k = Number.isFinite(sigmaThreshold) && sigmaThreshold > 0
    ? sigmaThreshold
    : DEFAULT_SIGMA_THRESHOLD
  // A count's band stops at zero; a signed metric's does not.
  const floor = (value: number) => (nonNegative ? Math.max(0, value) : value)
  const points: ChartDataPoint[] = data.map(point => {
    const baseline = bandSource(point)
    if (baseline == null) {
      return { ...point, expected_count: point.expected_count ?? null, stddev: point.stddev ?? null }
    }
    const [expected, stddev] = baseline
    const offset = k * stddev
    const band: [number, number] = [floor(expected - offset), expected + offset]
    return {
      ...point,
      expected_count: expected,
      stddev,
      band,
    }
  })
  // The normal range as a whisker on the expected point wherever the area
  // cannot paint it: a bucket whose neighbours carry no band. With
  // stored baselines most scored buckets form a run the area fills; a flagged
  // bucket keeps its whisker regardless, so its range reads at a glance.
  points.forEach((point, index) => {
    if (!point.band || point.expected_count == null) return
    const isolated = !points[index - 1]?.band && !points[index + 1]?.band
    if (!point.is_anomaly && !isolated) return
    point.expected_error = [point.expected_count - point.band[0], point.band[1] - point.expected_count]
  })

  if (partial?.first || partial?.last) markPartialBuckets(points, partial)

  // The forecast is its own hollow point with a whisker for its range, not a
  // dashed line from the last actual: drawn from a spike, that line fell
  // steeply at the right edge and read as "then it crashed".
  if (points.length > 0) {
    for (const point of forecast) {
      const offset = k * point.stddev
      const expected = nonNegative ? Math.max(0, point.expected_count) : point.expected_count
      const band: [number, number] = [floor(point.expected_count - offset), point.expected_count + offset]
      points.push({
        bucket: point.bucket,
        count: null,
        expected_count: null,
        stddev: null,
        forecast_expected: expected,
        forecast_band: band,
        forecast_error: [Math.max(0, expected - band[0]), Math.max(0, band[1] - expected)],
        is_forecast: true,
      })
    }
  }

  return points
}

/** Empty padding rows, typed for whichever row shape the chart uses. */
export function padRows<Row extends { bucket: string }>(
  rows: Row[],
  window: { from?: string; to?: string },
  granularity: MetricsGranularity,
  empty: (bucket: string) => Row,
): Row[] {
  const first = rows[0]
  const last = rows[rows.length - 1]
  if (!first || !last || (!window.from && !window.to)) return rows
  const { before, after } = windowPaddingBuckets(first.bucket, last.bucket, window, granularity)
  if (!before.length && !after.length) return rows
  return [...before.map(empty), ...rows, ...after.map(empty)]
}

// Exported for unit tests only — recharts never paints in jsdom.
export function padChartData(
  rows: ChartDataPoint[],
  window: { from?: string; to?: string },
  granularity: MetricsGranularity,
): ChartDataPoint[] {
  return padRows(rows, window, granularity, bucket => ({
    bucket,
    count: null,
    expected_count: null,
    stddev: null,
  }))
}

export interface SnappedAnnotation {
  id: string
  bucket: string
  label: string
  color: string
  source: ChartAnnotationSource
  description: string | null
  url: string | null
}

export function snapAnnotationsToBuckets(
  annotations: ChartAnnotation[] | undefined,
  data: ChartDataPoint[],
  windowEnd?: string,
): SnappedAnnotation[] {
  if (!annotations?.length || !data.length) return []
  // Categorical x-axis only renders ReferenceLine for x values that exist
  // on rendered points, so snap each annotation to the bucket that CONTAINS
  // it: the latest bucket whose start is <= the annotation. Nearest-start
  // snapping put an 18:00 signal on the next day at day granularity (F25).
  // Annotations before the window drop. One past the newest point but still
  // inside the requested window (`windowEnd`, i.e. "now" for live ranges)
  // lands on the newest bucket: the form defaults to "now", and with
  // collection lag that instant is hours past the last bucket, so "mark the
  // deploy I just did" silently drew nothing.
  const buckets = data.map(point => ({
    bucket: point.bucket,
    time: new Date(point.bucket).getTime(),
  }))
  const first = buckets[0]
  const last = buckets[buckets.length - 1]
  if (!first || !last) return []
  const previous = buckets[buckets.length - 2]
  const lastSpan = previous ? Math.max(0, last.time - previous.time) : 0
  const windowEndTime = windowEnd ? new Date(windowEnd).getTime() : Number.NaN
  const upperBound = Number.isNaN(windowEndTime)
    ? last.time + lastSpan
    : Math.max(last.time + lastSpan, windowEndTime)
  return annotations
    .map(annotation => {
      const annotationTime = new Date(annotation.bucket).getTime()
      if (Number.isNaN(annotationTime)) return null
      if (annotationTime < first.time || annotationTime > upperBound) {
        return null
      }
      let containing = first
      for (const candidate of buckets) {
        if (candidate.time <= annotationTime && candidate.time >= containing.time) {
          containing = candidate
        }
      }
      return {
        id: annotation.id,
        bucket: containing.bucket,
        label: annotation.label,
        color: annotationMarkerColor(annotation),
        // Rows cached before the column existed carry no source: manual.
        source: annotation.source ?? 'manual',
        description: annotation.description,
        url: safeAnnotationUrl(annotation.url),
      }
    })
    .filter((value): value is SnappedAnnotation => value !== null)
}

/**
 * Name the expected window on each flagged bucket it covers, for the tooltip.
 * A window the chart was not handed (outside the listed range) still says the
 * bucket was expected, without its name.
 */
export function withPlannedNotes(rows: ChartDataPoint[], events: PlannedEvent[] | undefined): ChartDataPoint[] {
  if (!rows.some(row => row.planned_event_id)) return rows
  const byId = new Map((events ?? []).map(event => [event.id, event]))
  return rows.map(row => {
    if (!row.planned_event_id) return row
    const event = byId.get(row.planned_event_id)
    const note = event
      ? `Expected window: ${event.label} · ${plannedEventExpectation(event.direction)}`
      : 'Inside an expected window'
    return { ...row, planned_note: note }
  })
}
