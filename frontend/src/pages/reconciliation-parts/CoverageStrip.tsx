import type { CoverageBucket } from '@/api/reconciliation'
import { Dot } from '@/components/primitives/dot'
import { coverageTone } from '@/lib/statusLexicon'
import {
  GRIDLINES_PCT,
  bucketLabelPct,
  bucketPct,
  bucketUnit,
  coverageColor,
  describeDataMatch,
  hasBucketData,
  hasCoverageVariation,
} from './reconciliationHelpers'

export function CoverageStrip({ items, days }: { items: CoverageBucket[]; days: number }) {
  const [head] = items
  if (!head) {
    return (
      <div className="flex-1 text-caption text-fg-tertiary">
        No data-match history yet.
      </div>
    )
  }
  const unit = bucketUnit(items)
  if (!hasCoverageVariation(items) && hasBucketData(head)) {
    // Constant coverage carries no per-bucket signal. A flat line across most
    // of the card said nothing without a scale, so say it in words.
    // The window comes from `days`, never from the bucket count.
    return (
      <div className="flex flex-1 items-center">
        <div
          role="img"
          aria-label="Data match steady across the window"
          className="inline-flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-caption border-border-subtle text-fg-secondary"
        >
          <Dot tone={coverageTone(bucketLabelPct(head))} size={6} />
          Stable in every {unit} with data
        </div>
      </div>
    )
  }
  return (
    <div className="flex-1">
      {/* role="img" with a spoken summary; the per-bucket values are in the
          visually hidden table below. The bars' `title`s cannot be reached by
          touch, keyboard or a screen reader, and their colour alone carried
          the tone. */}
      <div className="relative h-14" role="img" aria-label={describeDataMatch(items, days, unit)}>
        {GRIDLINES_PCT.map((line) => (
          <div
            key={line}
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 border-t border-dashed"
            style={{ bottom: `${line}%`, borderColor: 'var(--border-subtle)' }}
          />
        ))}
        <div className="relative flex h-full items-end gap-0.5">
          {items.map((bucket) => {
            if (!hasBucketData(bucket)) {
              // No occurrences is not "0% matched": a neutral dashed outline,
              // not the 2%-high danger-red bar it used to be.
              return (
                <div
                  key={bucket.bucket}
                  title={`${bucket.bucket}: no data`}
                  className="h-full flex-1 rounded-sm border border-dashed border-border"
                />
              )
            }
            const pct = bucketPct(bucket)
            return (
              <div
                key={bucket.bucket}
                title={`${bucket.bucket}: ${bucketLabelPct(bucket)}%`}
                className="flex-1 rounded-sm"
                style={{
                  height: `${Math.max(pct, 2)}%`,
                  background: coverageColor(pct),
                  opacity: 0.85,
                }}
              />
            )
          })}
        </div>
      </div>
      <table className="sr-only">
        <caption>Data match per {unit}</caption>
        <thead>
          <tr>
            <th scope="col">{unit === 'hour' ? 'Hour' : 'Day'}</th>
            <th scope="col">Matched</th>
          </tr>
        </thead>
        <tbody>
          {items.map((bucket) => (
            <tr key={bucket.bucket}>
              <td>{bucket.bucket}</td>
              <td>{hasBucketData(bucket) ? `${bucketLabelPct(bucket)}%` : 'no data'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div
        className="tnum mt-1.5 flex justify-between text-micro text-fg-tertiary"
      >
        <span>−{days}d</span>
        <span aria-hidden="true">scale 0–100%</span>
        <span>today</span>
      </div>
    </div>
  )
}
