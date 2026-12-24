import { LineChart, Table2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  formatTooltipLabel,
  seriesNounPlural,
  type SeriesNoun,
} from '@/components/ui/chart-format'
import type { MetricsGranularity } from '@/lib/metrics'

export interface ChartTableRow {
  bucket: string
  count: number | null
  expected_count: number | null
  is_anomaly?: boolean
  anomaly_direction?: 'spike' | 'drop' | null
  z_score?: number | null
  planned_note?: string
  band?: [number, number]
  forecast_expected?: number
  forecast_band?: [number, number]
  is_forecast?: boolean
  partial_from?: string
  partial_through?: string
}

export interface ChartTableAnnotation {
  bucket: string
  label: string
}

export interface ChartTablePlannedWindow {
  x1: string
  x2: string
  label: string
}

export function ChartViewToggle({
  viewMode,
  onToggle,
}: {
  viewMode: 'chart' | 'table'
  onToggle: () => void
}) {
  const showingTable = viewMode === 'table'
  return (
    <Button
      type="button"
      variant="ghost"
      size="xs"
      onClick={onToggle}
      aria-pressed={showingTable}
      className="text-fg-tertiary hover:text-foreground"
    >
      {showingTable ? (
        <>
          <LineChart aria-hidden="true" />
          Show as chart
        </>
      ) : (
        <>
          <Table2 aria-hidden="true" />
          Show as table
        </>
      )}
    </Button>
  )
}

function formatAnomalyNote(row: ChartTableRow): string {
  const parts: string[] = []
  if (row.anomaly_direction === 'spike' || row.anomaly_direction === 'drop') {
    parts.push(row.anomaly_direction)
  }
  if (row.z_score != null && Number.isFinite(row.z_score)) {
    const sign = row.z_score > 0 ? '+' : ''
    parts.push(`${sign}${row.z_score.toFixed(1)}σ`)
  }
  return parts.length > 0 ? `Anomaly (${parts.join(', ')})` : 'Anomaly'
}

function bucketTimestamp(bucket: string): number {
  return Date.parse(bucket)
}

function matchingPlannedLabels(
  row: ChartTableRow,
  plannedWindows: readonly ChartTablePlannedWindow[],
): string[] {
  if (row.planned_note) return [row.planned_note]
  const ts = bucketTimestamp(row.bucket)
  if (!Number.isFinite(ts) || plannedWindows.length === 0) return []
  const labels: string[] = []
  for (const window of plannedWindows) {
    const start = bucketTimestamp(window.x1)
    const end = bucketTimestamp(window.x2)
    if (Number.isFinite(start) && Number.isFinite(end) && ts >= start && ts <= end) {
      labels.push(`Expected window: ${window.label}`)
    }
  }
  return labels
}

function statusItemsForRow(
  row: ChartTableRow,
  annotationsByBucket: Map<string, string[]>,
  plannedWindows: readonly ChartTablePlannedWindow[],
): Array<{ text: string; tone: 'danger' | 'neutral' }> {
  const items: Array<{ text: string; tone: 'danger' | 'neutral' }> = []
  if (row.is_forecast) {
    items.push({ text: 'Forecast', tone: 'neutral' })
  }
  if (row.is_anomaly) {
    items.push({
      text: formatAnomalyNote(row),
      tone: row.planned_note ? 'neutral' : 'danger',
    })
  }
  if (row.partial_from || row.partial_through) {
    items.push({ text: 'Partial bucket', tone: 'neutral' })
  }
  for (const planned of matchingPlannedLabels(row, plannedWindows)) {
    items.push({ text: planned, tone: 'neutral' })
  }
  for (const label of annotationsByBucket.get(row.bucket) ?? []) {
    items.push({ text: label, tone: 'neutral' })
  }
  return items
}

export function MetricsDataTable({
  rows,
  granularity,
  seriesLabel,
  formatValue,
  height,
  annotations = [],
  plannedWindows = [],
}: {
  rows: readonly ChartTableRow[]
  granularity: MetricsGranularity
  seriesLabel: SeriesNoun
  formatValue: (value: number) => string
  height: number
  annotations?: readonly ChartTableAnnotation[]
  plannedWindows?: readonly ChartTablePlannedWindow[]
}) {
  const visibleRows = rows.filter(row => row.count != null || row.forecast_expected != null)
  const annotationsByBucket = new Map<string, string[]>()
  for (const annotation of annotations) {
    const list = annotationsByBucket.get(annotation.bucket)
    if (list) list.push(annotation.label)
    else annotationsByBucket.set(annotation.bucket, [annotation.label])
  }

  const rowStatuses = visibleRows.map(row =>
    statusItemsForRow(row, annotationsByBucket, plannedWindows),
  )
  const showExpected = visibleRows.some(
    row => row.expected_count != null || row.forecast_expected != null,
  )
  const showRange = visibleRows.some(row => row.band != null || row.forecast_band != null)
  const showStatus = rowStatuses.some(items => items.length > 0)
  const caption = `${seriesNounPlural(seriesLabel)} over time`

  return (
    <div
      role="region"
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- Intentional scroll target.
      tabIndex={0}
      aria-label={`${caption} data table`}
      style={{ maxHeight: Math.max(height, 240) }}
      className="overflow-auto rounded-md border border-border-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <table className="w-full border-collapse text-left text-caption">
        <caption className="sr-only">{caption}</caption>
        <thead className="sticky top-0 bg-surface text-fg-tertiary">
          <tr className="border-b border-border-subtle">
            <th scope="col" className="px-3 py-2 font-medium whitespace-nowrap">
              Time
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium whitespace-nowrap">
              Actual
            </th>
            {showExpected && (
              <th scope="col" className="px-3 py-2 text-right font-medium whitespace-nowrap">
                Expected
              </th>
            )}
            {showRange && (
              <th scope="col" className="px-3 py-2 text-right font-medium whitespace-nowrap">
                Normal range
              </th>
            )}
            {showStatus && (
              <th scope="col" className="px-3 py-2 font-medium whitespace-nowrap">
                Status
              </th>
            )}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-subtle">
          {visibleRows.map((row, index) => {
            const expected = row.expected_count ?? row.forecast_expected ?? null
            const range = row.band ?? row.forecast_band ?? null
            const statuses = rowStatuses[index] ?? []
            return (
              <tr key={row.bucket} className="text-fg-secondary">
                <td className="px-3 py-1.5 whitespace-nowrap text-foreground">
                  {formatTooltipLabel(row.bucket, granularity)}
                </td>
                <td className="px-3 py-1.5 text-right tabular-nums whitespace-nowrap">
                  {row.count != null ? formatValue(row.count) : '—'}
                </td>
                {showExpected && (
                  <td className="px-3 py-1.5 text-right tabular-nums whitespace-nowrap">
                    {expected != null ? formatValue(expected) : '—'}
                  </td>
                )}
                {showRange && (
                  <td className="px-3 py-1.5 text-right tabular-nums whitespace-nowrap">
                    {range != null ? `${formatValue(range[0])}–${formatValue(range[1])}` : '—'}
                  </td>
                )}
                {showStatus && (
                  <td className="px-3 py-1.5">
                    {statuses.length > 0 ? (
                      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        {statuses.map((item, statusIndex) =>
                          item.tone === 'danger' ? (
                            <span
                              key={statusIndex}
                              className="inline-flex items-center rounded-sm bg-danger-soft px-1.5 py-0.5 text-danger font-medium"
                            >
                              {item.text}
                            </span>
                          ) : (
                            <span key={statusIndex} className="text-fg-tertiary">
                              {item.text}
                            </span>
                          ),
                        )}
                      </span>
                    ) : (
                      '—'
                    )}
                  </td>
                )}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function MetricsMultiSeriesTable({
  series,
  rows,
  granularity,
  seriesLabel,
  formatValue,
  height,
}: {
  series: readonly { key: string; label: string }[]
  rows: readonly (Record<string, string | number | boolean> & { bucket: string })[]
  granularity: MetricsGranularity
  seriesLabel: SeriesNoun
  formatValue: (value: number) => string
  height: number
}) {
  const visibleRows = rows.filter(row =>
    series.some(item => typeof row[item.key] === 'number'),
  )
  const caption = `${seriesNounPlural(seriesLabel)} breakdown over time`

  return (
    <div
      role="region"
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- Intentional scroll target.
      tabIndex={0}
      aria-label={`${caption} data table`}
      style={{ maxHeight: Math.max(height, 240) }}
      className="overflow-auto rounded-md border border-border-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <table className="w-full border-collapse text-left text-caption">
        <caption className="sr-only">{caption}</caption>
        <thead className="sticky top-0 bg-surface text-fg-tertiary">
          <tr className="border-b border-border-subtle">
            <th scope="col" className="px-3 py-2 font-medium whitespace-nowrap">
              Time
            </th>
            {series.map(item => (
              <th
                key={item.key}
                scope="col"
                className="px-3 py-2 text-right font-medium whitespace-nowrap"
              >
                {item.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-subtle">
          {visibleRows.map(row => (
            <tr key={row.bucket} className="text-fg-secondary">
              <td className="px-3 py-1.5 whitespace-nowrap text-foreground">
                {formatTooltipLabel(row.bucket, granularity)}
              </td>
              {series.map(item => {
                const value = row[item.key]
                const isAnomaly = Boolean(row[`${item.key}__anomaly`])
                const direction = row[`${item.key}__direction`]
                const anomalyText =
                  direction === 'spike' || direction === 'drop' ? direction : 'anomaly'
                return (
                  <td
                    key={item.key}
                    className="px-3 py-1.5 text-right tabular-nums whitespace-nowrap"
                  >
                    {typeof value === 'number' ? (
                      <span className="inline-flex items-center justify-end gap-1.5">
                        <span>{formatValue(value)}</span>
                        {isAnomaly && (
                          <span className="rounded-sm bg-danger-soft px-1.5 py-0.5 text-danger font-medium">
                            {anomalyText}
                          </span>
                        )}
                      </span>
                    ) : (
                      '—'
                    )}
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
