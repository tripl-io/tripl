import { memo, useContext } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowDown, ArrowUp, CheckCircle2, GripVertical } from 'lucide-react'
import { usersApi } from '@/api/users'
import { Checkbox } from '@/components/ui/checkbox'
import { UserAvatar } from '@/components/ui/user-avatar'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { Chip, type ChipTone } from '@/components/primitives/chip'
import { Dot } from '@/components/primitives/dot'
import { Sparkline } from '@/components/primitives/sparkline'
import { formatDateTime, formatRelativeTime } from '@/lib/datetime'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { METRIC_INTERVAL_LABEL, formatMetricValue } from '@/lib/metricFormat'
import { getMetricMonitoringPath } from '@/lib/monitoring'
import { usersKey } from '@/lib/queryKeys'
import {
  METRIC_KIND_LABEL,
  METRIC_STATUS_LABEL,
  type MetricDefinitionListItem,
} from '@/types'
import {
  CatalogNowContext,
  KIND_CHIP_LABEL,
  METRIC_GRID,
  PHONE_CELL,
  STATUS_TONE,
  UPDATED_CELL,
  VIEWER_GRID,
  VIEWER_PHONE_CELL,
} from './metricsCatalogHelpers'
import { MetricRowMenu } from './MetricRowMenu'

function RelativeTime({ iso }: { iso: string }) {
  return <>{formatRelativeTime(iso, useContext(CatalogNowContext))}</>
}

interface MetricRowProps {
  metric: MetricDefinitionListItem
  slug?: string
  canReorder: boolean
  /** False for a viewer: no select box and no row menu (every item writes). */
  canWrite: boolean
  existingNames: ReadonlySet<string>
  isSelected: boolean
  onToggleSelected: (id: string) => void
  /** The single row the demo scenario's collect step points at. */
  isCoachTarget: boolean
  /** This row is the metric the demo scenario is tracking to its chart. */
  isScenarioMetric: boolean
}

export const MetricRow = memo(function MetricRow({
  metric,
  slug,
  canReorder,
  canWrite,
  existingNames,
  isSelected,
  onToggleSelected,
  isCoachTarget,
  isScenarioMetric,
}: MetricRowProps) {
  const navigate = useNavigate()
  const href = slug ? getMetricMonitoringPath(slug, metric.id) : undefined
  // The roster names an owned metric's owner; rows share the one request,
  // and a catalog with no owners makes none.
  const { data: users } = useQuery({
    queryKey: usersKey(),
    queryFn: () => usersApi.list(),
    enabled: !!metric.owner_id,
    meta: SILENT_ERROR_META,
  })
  const owner = metric.owner_id ? users?.find(user => user.id === metric.owner_id) : undefined
  const ownerName = owner ? owner.name || owner.email : null
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: metric.id,
    disabled: !canReorder,
  })
  const signal = metric.latest_signal
  // Only a signal from the latest scan reflects an active anomaly. A "recent"
  // (older) signal means the most recent scan was clean, so the current
  // observation is normal — don't pulse the dot, tone the value, or mark the
  // last (now-normal) spark point.
  const isActiveSignal = !!signal && signal.state !== 'recent'
  const signalTone: ChipTone | undefined = isActiveSignal
    ? signal.direction === 'drop'
      ? 'warning'
      : 'danger'
    : undefined
  const SignalIcon = signal?.direction === 'drop' ? ArrowDown : ArrowUp
  const anomalyIdx = isActiveSignal && metric.spark.length > 0 ? metric.spark.length - 1 : null
  const cell = canWrite ? PHONE_CELL : VIEWER_PHONE_CELL

  // Latest-cell tooltip: prefer the actual bucket time of the
  // latest value, then a signal's bucket, else fall back to the collection
  // cadence so the cell always carries some temporal context.
  const bucketIso = metric.latest_bucket ?? metric.latest_signal?.bucket ?? null
  const latestTitle = bucketIso
    ? `Latest point: ${formatDateTime(bucketIso)}`
    : metric.interval
      ? `Collected ${METRIC_INTERVAL_LABEL[metric.interval].toLowerCase()}`
      : undefined

  // No tabIndex and no key handler on the row: the name Link is the keyboard
  // route to the same page, so a focusable row only added a second Tab stop
  // per row that did the same thing, announced as every cell run together.
  // The row click stays for the pointer, as a bigger target.
  return (
    // eslint-disable-next-line jsx-a11y/click-events-have-key-events -- pointer-only convenience; the name Link is the keyboard route
    <div
      ref={setNodeRef}
      role="row"
      // Height follows the Appearance density: `--row-h` is the floor,
      // so compact rows sit tighter and comfy rows open up like the Events table.
      className={`${canWrite ? METRIC_GRID : VIEWER_GRID} min-h-(--row-h) border-b py-1.5 last:border-0 ${
        href ? 'cursor-pointer transition-colors hover:bg-[var(--surface-hover)]' : 'cursor-default'
      } border-border-subtle`}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
        opacity: isDragging ? 0.6 : undefined,
        position: 'relative',
        zIndex: isDragging ? 1 : undefined,
      }}
      onClick={href ? () => navigate(href) : undefined}
    >
      {canWrite && (
        <>
          <span role="cell" className={PHONE_CELL.grip}>
            {canReorder ? (
              <button
                type="button"
                aria-label={`Reorder ${metric.display_name}`}
                // Dragging a row on a phone is impractical; the handle stays
                // for a pointer from md up.
                className="flex cursor-grab touch-none items-center justify-center rounded-sm p-0.5 hover:bg-[var(--surface-hover)] active:cursor-grabbing max-md:hidden text-fg-tertiary"
                onClick={event => event.stopPropagation()}
                {...attributes}
                {...listeners}
              >
                <GripVertical className="h-3.5 w-3.5" />
              </button>
            ) : null}
          </span>
          <span role="cell" className={PHONE_CELL.select}>
            <Checkbox
              aria-label={`Select ${metric.display_name}`}
              checked={isSelected}
              onCheckedChange={() => onToggleSelected(metric.id)}
              onClick={event => event.stopPropagation()}
            />
          </span>
        </>
      )}
      <span role="cell" className={`flex min-w-0 items-center gap-2 ${cell.name}`}>
        {signalTone ? (
          <Dot tone={signalTone} pulse size={7} label={`Open signal: ${signal?.direction}`} />
        ) : (
          <span
            className="inline-block h-[7px] w-[7px] shrink-0 rounded-full"
            style={{ background: metric.color }}
          />
        )}
        {href ? (
          // The scenario completes see-chart the moment the chart route opens, so
          // a mark on the chart itself would never be read: it points here, at the
          // link to the metric the user just collected.
          <ScenarioCoachMark step="live-loop/see-chart" when={isScenarioMetric}>
            <Link
              to={href}
              onClick={event => event.stopPropagation()}
              // A wide kind chip can still clip a long name, and the name is the
              // one cell a reader cannot reconstruct from the rest of the row —
              // so it carries its own tooltip, as the Latest cell below already
              // does.
              title={metric.display_name}
              className="truncate text-body-sm font-medium no-underline hover:underline text-fg"
            >
              {metric.display_name}
            </Link>
          </ScenarioCoachMark>
        ) : (
          <span className="truncate text-body-sm font-medium" title={metric.display_name}>
            {metric.display_name}
          </span>
        )}
        {/* A kind tag is an outline pill, a status a soft one. */}
        <Chip variant="outline" title={METRIC_KIND_LABEL[metric.kind]}>
          {KIND_CHIP_LABEL[metric.kind]}
        </Chip>
        {/* Who answers for the metric. In the name's flexible track:
            the 84px Status cell has no room left beside its chip and check. */}
        {ownerName && <UserAvatar name={ownerName} size={18} label={`Owner: ${ownerName}`} />}
      </span>
      <span
        role="cell"
        title={latestTitle}
        // A figure, not an identifier: sans with tabular digits,
        // right-aligned so magnitudes line up.
        className={`tnum truncate text-body-sm font-medium md:text-right ${cell.latest}`}
        style={{ color: signalTone ? `var(--${signalTone})` : 'var(--fg)' }}
      >
        {/* The direction in a shape, not only in the figure's colour; the dot
            beside the name says it in words. */}
        {isActiveSignal && (
          <SignalIcon aria-hidden="true" className="mr-0.5 inline h-3 w-3 align-[-1px]" />
        )}
        {formatMetricValue(metric.latest_value, metric.unit)}
        {/* The Updated column is gone on a phone; the time of the point
            behind the figure rides beside it, so a 0% left by a bucket
            that never filled reads as dated, not current. */}
        <span className="block text-micro font-normal text-fg-tertiary md:hidden">
          <RelativeTime iso={metric.latest_bucket ?? metric.updated_at} />
        </span>
      </span>
      <span role="cell" className={PHONE_CELL.dropped}>
        {metric.spark.length > 0 ? (
          <Sparkline data={metric.spark} color={metric.color} anomalyIdx={anomalyIdx} width={96} height={22} />
        ) : (
          <span className="text-caption text-fg-tertiary">
            —
          </span>
        )}
      </span>
      <span role="cell" className={`flex items-center gap-1 ${cell.status}`}>
        <Chip tone={STATUS_TONE[metric.status]}>
          {METRIC_STATUS_LABEL[metric.status]}
        </Chip>
        {/* The review state events already show, so a reader can tell which
            metrics are vetted. */}
        {metric.reviewed && (
          <span title="Reviewed" className="inline-flex shrink-0 text-success">
            <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="sr-only">Reviewed</span>
          </span>
        )}
      </span>
      <span
        role="cell"
        className={`tnum text-right text-micro ${UPDATED_CELL} text-fg-tertiary`}
      >
        <RelativeTime iso={metric.updated_at} />
      </span>
      {canWrite && (
        <span role="cell" className={`flex justify-end ${PHONE_CELL.menu}`}>
          {slug ? (
            <MetricRowMenu
              metric={metric}
              slug={slug}
              existingNames={existingNames}
              isCoachTarget={isCoachTarget}
            />
          ) : null}
        </span>
      )}
    </div>
  )
})
