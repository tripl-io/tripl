import { Link } from 'react-router-dom'
import { ArrowDown, ArrowUp } from 'lucide-react'
import { Dot } from '@/components/primitives/dot'
import { Sparkline, SparklineSkeleton } from '@/components/primitives/sparkline'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { alertInboxStatusLabel } from '@/lib/alertStatus'
import { formatRelativeTime, formatShortTimestamp, formatUtcOffset } from '@/lib/datetime'
import { formatSignalEffect, formatSignalEffectDetail, getMonitoringPath } from '@/lib/monitoring'
import { signalSparkline } from '@/lib/monitoringSignalSeries'
import { getAlertingPath } from '@/lib/navigation'
import { signalMagnitudeWord } from '@/lib/signalMagnitude'
import { formatSignalValues, signalTimeTitle } from '@/lib/signalMetricFormat'
import {
  signalScopeLabel,
  signalScopeRefLabel,
  unnamedScopeLabel,
} from '@/lib/signalScope'
import { signalDirectionColor, signalDirectionTone } from '@/lib/statusLexicon'
import type { MonitoringSignal, SignalSeries, SignalVerdictKind } from '@/types'
import { SignalActions } from '../anomalies/SignalActions'
import { signalIncidentId, triageStatusLabel } from '../anomalies/signalTriage'
import {
  ANOMALY_GRID,
  isLinkableScope,
  type AnomalyCoachStep,
} from './anomaliesHelpers'

/**
 * Stand-in for a scope the server could not name (its event/metric was deleted
 * out from under the anomaly row).
 *
 * Deliberately not the `scope_ref`: a hex prefix reads as a name, and the same
 * incident the activity rail calls `spot_auto_change_model` then appears here as
 * "Event d4c684dd" — two names for one incident, depending on the page.
 * The ref stays in the accessible name and the tooltip so the row
 * is still traceable.
 *
 * Words and not a shimmer bar. `animate-pulse` is this app's Skeleton
 * (`components/ui/skeleton.tsx`), and OverviewPage uses the identical `h-3 w-32`
 * one to mean "fetching" — while the table here is already gated on the
 * signals query's first load and a rendered row's name is server-resolved. So the
 * pulse could only ever mean "will never resolve" and read as "still arriving":
 * the operator waits and refreshes on a terminal state. `role="img"` stays so
 * the ref remains the accessible name rather than being replaced by the
 * stand-in wording.
 */
function UnnamedScope({ signal }: { signal: MonitoringSignal }) {
  const ref = signalScopeRefLabel(signal)
  return (
    <span
      role="img"
      aria-label={ref}
      title={ref}
      className="italic text-fg-tertiary"
    >
      {unnamedScopeLabel(signal)}
    </span>
  )
}

/**
 * One anomaly. A linkable row is a real link: the label is an `<a>`
 * whose `::after` is stretched over the row, so the whole row stays the click
 * target while Cmd/Ctrl-click, middle-click and "open in new tab" work, and a
 * screen reader announces a link rather than a table row it cannot act on.
 */
export function AnomalyRow({
  slug,
  signal,
  series,
  seriesPending,
  coached = false,
  coachStep = 'explore/visit-anomaly',
  onPickVerdict,
}: {
  slug?: string
  signal: MonitoringSignal
  series: SignalSeries | undefined
  seriesPending: boolean
  /** The row the demo scenario's anomaly step points at. */
  coached?: boolean
  /** Which demo step points at it. */
  coachStep?: AnomalyCoachStep
  onPickVerdict: (signal: MonitoringSignal, verdict: SignalVerdictKind) => void
}) {
  const sparkline = signalSparkline(series)
  const label = signalScopeLabel(signal)
  const isDrop = signal.direction === 'drop'
  const DirIcon = isDrop ? ArrowDown : ArrowUp
  const severityColor = signalDirectionColor(signal.direction)
  const effectDetail = formatSignalEffectDetail(signal)
  const href = slug && isLinkableScope(signal) ? getMonitoringPath(slug, signal) : undefined
  const triageStatus = triageStatusLabel(signal)
  const incidentId = signalIncidentId(signal)
  const incidentStatus = signal.incident?.status ?? signal.incident_status ?? null
  // The "Spike on" / "Drop on" prefix is visual on sm+ only: on a phone the
  // arrow already carries the direction and the words cost the scope name
  // most of its width. `sr-only` rather than `hidden` keeps it in the
  // link's accessible name at every width, since the arrow is aria-hidden.
  // The separating space sits outside the span: inside it, the name ran the
  // words together ("Spike onMetric · …"). Out of flow on phones, the prefix
  // leaves that space at the line start, where it collapses away.
  const text = (
    <>
      <span className="sr-only">{isDrop ? 'Drop' : 'Spike'} on</span>{' '}
      {label ?? <UnnamedScope signal={signal} />}
    </>
  )
  // Two lines at every width rather than "Event · Home Sc…": the kind prefix is
  // what tells the event Home Screen View from the event type Screen View. The
  // "Spike/Drop on" words are screen-reader only; sighted users get the arrow
  // and colour beside it, so the name has the whole line;
  // the badges sit on a line of their own and cannot push it out.
  // `anywhere` rather than `break-words`: a long snake_case name then starts on
  // the line after "Event ·" instead of being pushed whole onto the second
  // line, which left "Event ·" alone on the first.
  const textClass = 'line-clamp-2 [overflow-wrap:anywhere] text-body-sm font-medium'

  return (
    <div
      role="row"
      // The row height follows the Density setting, as the Events
      // table's does.
      className={`${ANOMALY_GRID} relative min-h-(--row-h) border-b py-2 last:border-0 ${
        href ? 'transition-colors hover:bg-[var(--surface-hover)]' : ''
      } ${signal.hidden ? 'opacity-70' : ''} border-border-subtle`}
    >
      <span role="cell" className="flex min-w-0 items-center gap-2">
        {/* Static in a list: with every row pulsing, a flooded project
            shimmered and motion stopped meaning "new". */}
        <Dot tone={signalDirectionTone(signal.direction)} size={7} />
        <DirIcon aria-hidden="true" className="h-3.5 w-3.5 shrink-0" style={{ color: severityColor }} />
        <span className="flex min-w-0 flex-1 flex-col">
        {href ? (
          <ScenarioCoachMark step={coachStep} when={coached}>
            <Link
              to={href}
              data-anomaly-label=""
              className={`${textClass} no-underline outline-none after:absolute after:inset-0 after:rounded-sm focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-[var(--accent)] text-fg`}
            >
              {text}
            </Link>
          </ScenarioCoachMark>
        ) : (
          <span data-anomaly-label="" className={`${textClass} text-fg`}>
            {text}
          </span>
        )}
        {(signal.incident_child || triageStatus || (slug && incidentId)) && (
          <span className="flex flex-wrap items-center gap-x-1.5">
          {signal.incident_child && (
            <span
              // `relative` lifts it over the row link so its tooltip still shows.
              className="relative shrink-0 whitespace-nowrap text-micro text-fg-tertiary"
              title={`This scope fired as part of a project-total ${isDrop ? 'drop' : 'spike'} on the same bucket`}
            >
              {/* Says what it means; "part of total" read as a data annotation.
                  A child is keyed to its parent by direction too, so a
                  drop child sits under a total drop, never a spike. */}
              within total {isDrop ? 'drop' : 'spike'}
          </span>
        )}
        {/* The verdict a user gave this signal. A hidden one is
            listed only under "Show hidden". */}
        {triageStatus && (
          <span
            className="relative shrink-0 whitespace-nowrap text-micro text-fg-tertiary"
            title={(signal.verdict ? signal.verdict.note : signal.expected_note) ?? undefined}
          >
            {triageStatus}
          </span>
        )}
        {/* The incident a rule routed this signal into, so the queue that
            owes work is one click away. `relative` lifts it over the
            row link. */}
        {slug && incidentId && (
          <Link
            to={getAlertingPath(slug, { incidentId })}
            className="relative shrink-0 whitespace-nowrap text-micro no-underline hover:underline text-accent"
            // An explicit name: the status span below would join it without a space.
            aria-label={incidentStatus ? `Incident · ${alertInboxStatusLabel(incidentStatus).toLowerCase()}` : undefined}
          >
            Incident
            {/* The status on every width: muted and open rows must not look alike. */}
            {incidentStatus && ` · ${alertInboxStatusLabel(incidentStatus).toLowerCase()}`}
          </Link>
        )}
          </span>
        )}
        </span>
      </span>
      {/* The shape of the move, flagged bucket marked: a one-off spike, a
          sustained rise and a slow drift read differently at a glance.
          A catalog-metric row has no scan series, so it stays blank. */}
      <span role="cell" className="hidden sm:block">
        {sparkline ? (
          <Sparkline
            data={sparkline.data}
            anomalyIdx={sparkline.anomalyIdx}
            width={80}
            height={20}
            variant="line-only"
          />
        ) : seriesPending && signal.scope_type !== 'metric' ? (
          <SparklineSkeleton width={80} height={20} />
        ) : (
          // A muted dash, not an empty gap: the column reads as intentionally
          // blank on the rows with no series (a drop to zero, an old signal).
          <span aria-hidden="true" className="text-caption text-fg-faint" title="No volume series for this signal">
            —
          </span>
        )}
      </span>
      {/* The change first, in the direction colour: "+203%" where the row used
          to print z=40.7. The magnitude word rides underneath and the
          z-score in the tooltip, for whoever wants them. Figures in
          sans with tabular digits: numbers, not code. `relative` lifts
          the figure over the row link so its tooltip shows. */}
      <span role="cell" className="flex flex-col items-end text-right">
        <span
          className="tnum relative whitespace-nowrap text-body-sm font-semibold"
          style={{ color: severityColor }}
          title={effectDetail}
        >
          {formatSignalEffect(signal)}
        </span>
        <span className="hidden text-micro sm:block text-fg-tertiary">
          {signalMagnitudeWord(signal)}
        </span>
      </span>
      <span
        role="cell"
        className="tnum truncate text-caption sm:text-right text-fg-tertiary"
      >
        {formatSignalValues(signal)}
        {/* The "Actual / expected" header is sm+ only: a phone names the
            second figure itself. */}
        <span className="sm:hidden"> expected</span>
      </span>
      {/* On a phone the times take a third line of their own, across both
          columns: in the change's column they made it as wide as the
          timestamp, and the scope name lost that width to a "+199%". */}
      <span
        role="cell"
        className="tnum text-caption text-fg-tertiary max-sm:col-span-2 sm:text-right"
      >
        {/* `relative` lifts it over the row link, so the tooltip naming this as
            the bucket's start is reachable. */}
        <time
          dateTime={signal.bucket}
          title={signalTimeTitle('Bucket starting', signal.bucket)}
          className="relative"
        >
          {formatShortTimestamp(signal.bucket, { today: true })}
        </time>
        {/* The zone is in the tooltip, which a phone cannot show. */}
        <span className="sm:hidden"> {formatUtcOffset(new Date(signal.bucket))}</span>
        {/* When the detector caught it, which can be long after the bucket
            began — an hourly bucket is flagged at the scan after it. Under
            the bucket from sm up, after it on a phone's one line. */}
        {signal.detected_at && (
          <>
            <span aria-hidden="true" className="sm:hidden"> · </span>
            <time
              dateTime={signal.detected_at}
              title={signalTimeTitle('Detected', signal.detected_at)}
              className="relative text-micro text-fg-tertiary sm:block"
            >
              found {formatRelativeTime(signal.detected_at)}
            </time>
          </>
        )}
      </span>
      <span
        role="cell"
        className="relative col-start-3 row-span-2 row-start-1 flex justify-end sm:col-start-auto sm:row-span-1 sm:row-start-auto"
      >
        {slug && <SignalActions slug={slug} signal={signal} href={href} onPickVerdict={onPickVerdict} />}
      </span>
    </div>
  )
}
