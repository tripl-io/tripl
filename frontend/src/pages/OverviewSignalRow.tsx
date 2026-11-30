import { Link } from 'react-router-dom'
import { Dot } from '@/components/primitives/dot'
import { formatShortTimestamp } from '@/lib/datetime'
import { formatSignalEffect, formatSignalEffectDetail, getMonitoringPath } from '@/lib/monitoring'
import { formatSignalValues, signalTimeTitle } from '@/lib/signalMetricFormat'
import { signalScopeLabel, signalScopeRefLabel, unnamedScopeLabel } from '@/lib/signalScope'
import { signalDirectionColor, signalDirectionTone } from '@/lib/statusLexicon'
import type { MonitoringSignal } from '@/types'

/** One open signal on Home: what changed, against what, when, and by how much. */
export function SignalRow({
  slug,
  signal,
}: {
  slug: string
  signal: MonitoringSignal
}) {
  const verb = signal.direction === 'drop' ? 'Drop' : 'Spike'
  const scopeLabel = signalScopeLabel(signal)
  // Full text drives both the visible label and its hover tooltip so a long
  // scope name (e.g. page_value_question_page_value_…) stays readable when the
  // row ellipsizes. When the server could not name the scope the tooltip is
  // where its ref goes — visible, that hex prefix reads as a name and puts a
  // second name on an incident the activity rail already named.
  const signalSummary = `${verb} on ${scopeLabel ?? unnamedScopeLabel(signal)}`
  const signalTitle = `${verb} on ${scopeLabel ?? signalScopeRefLabel(signal)}`
  return (
    <Link
      to={getMonitoringPath(slug, signal)}
      className="flex min-h-(--row-h) items-center gap-2 py-1 no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit"
    >
      {/* Static: only the Open signals KPI pulses, so motion still means
          "live" rather than shimmering down every row. */}
      <Dot tone={signalDirectionTone(signal.direction)} size={7} />
      <span className="flex-1 truncate text-body-sm font-medium" title={signalTitle}>
        {signalSummary}
      </span>
      {/* "7,173 vs 2,403 expected" and the bucket it counts, as the Anomalies
          page's columns say: bare "7,173 vs 2,403" named neither the baseline
          nor the time. */}
      <span className="tnum hidden shrink-0 text-caption sm:inline text-fg-tertiary">
        {`${formatSignalValues(signal)} expected`}
      </span>
      <time
        dateTime={signal.bucket}
        title={signalTimeTitle('Bucket starting', signal.bucket)}
        className="tnum hidden shrink-0 text-caption md:inline text-fg-tertiary"
      >
        {formatShortTimestamp(signal.bucket, { today: true })}
      </time>
      {/* "+203%", not z=40.7: the change in the reader's terms, with the
          magnitude word and z-score on hover. */}
      <span
        className="tnum w-24 shrink-0 text-right text-caption font-semibold"
        style={{ color: signalDirectionColor(signal.direction) }}
        title={formatSignalEffectDetail(signal)}
      >
        {formatSignalEffect(signal)}
      </span>
    </Link>
  )
}
