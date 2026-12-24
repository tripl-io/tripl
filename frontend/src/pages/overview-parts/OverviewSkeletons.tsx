import { Skeleton } from '@/components/ui/skeleton'

/**
 * The loaded card's shape, held while the series is in flight.
 *
 * The panel is the first content under the KPI strip, and it sat on a bare
 * "Loading…" in an empty box for 2.2 s after the KPI numbers, the 14d sparkline,
 * Top events, the open signals and Recent activity had all rendered — pending, but
 * reading as broken. The blocks match the loaded layout (figure + caption beside
 * a 48px chart that fills the row) so the card reserves its height.
 */
export function VolumeSkeleton() {
  return (
    <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
      <div className="flex flex-col gap-1">
        <Skeleton className="h-7 w-24" />
        <Skeleton className="h-3 w-32" />
      </div>
      <Skeleton className="h-12 min-w-[8rem] flex-1" />
      {/* Skeleton is aria-hidden, so the pending state still needs to be said. */}
      <span role="status" className="sr-only">
        Loading volume…
      </span>
    </div>
  )
}

/**
 * A panel body's rows while its query is in flight: the loaded shape instead of
 * a "Loading…" word, so the cards hold their height. One
 * `role="status"` with the label; the bars are aria-hidden.
 */
export function RowsSkeleton({ rows, label }: { rows: number; label: string }) {
  return (
    <div role="status" aria-live="polite" aria-busy="true" className="space-y-2.5">
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="flex items-center gap-3">
          <Skeleton className="h-3 w-1/3" />
          <Skeleton className="h-3 flex-1" />
          <Skeleton className="h-3 w-12" />
        </div>
      ))}
    </div>
  )
}
