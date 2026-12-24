import type { ComponentProps } from 'react'
import { Link } from 'react-router-dom'
import { ErrorState } from '@/components/error-state'
import { Sparkline } from '@/components/primitives/sparkline'
import { Panel } from '@/components/settings/kit'
import { DemoHistoryFillNotice } from '@/demo/DemoHistoryFillNotice'
import { formatNumber } from '@/lib/format'
import { formatRatioDelta } from '@/lib/percentDelta'
import { PanelLink } from '../OverviewPanelLink'
import { VolumeSkeleton } from './OverviewSkeletons'
import {
  VOLUME_SUBTITLE,
  VOLUME_WINDOW_DAYS,
  volumeChartLabel,
  volumeHeadlineLabel,
  type VolumeSummary,
} from './overviewHelpers'

export function OverviewVolumePanel({
  volumeScanName,
  isVolumePending,
  projectTotalPath,
  volumePointsLength,
  volumeCounts,
  volumeSummary,
  volumeCadence,
  chartStyle,
  isError,
  error,
  onRetry,
}: {
  volumeScanName: string | null
  isVolumePending: boolean
  projectTotalPath: string | null
  volumePointsLength: number
  volumeCounts: number[]
  volumeSummary: VolumeSummary
  volumeCadence: string | null
  chartStyle: ComponentProps<typeof Sparkline>['variant']
  isError: boolean
  error: unknown
  onRetry: () => void
}) {
  return (
    <Panel
      // The window is in the title because the card is capped at it; the
      // sibling panel below already names its own ("Top events · 48h").
      title={
        volumeScanName
          ? `Volume · ${volumeScanName} · ${VOLUME_WINDOW_DAYS}d`
          : `Volume · ${VOLUME_WINDOW_DAYS}d`
      }
      // Held through the pending state as well, so the header keeps its second
      // line instead of growing one when the series lands.
      subtitle={volumeScanName || isVolumePending ? VOLUME_SUBTITLE : undefined}
      // The card leads to the chart it summarises.
      right={
        projectTotalPath && volumePointsLength > 0 ? (
          <PanelLink to={projectTotalPath}>Open chart</PanelLink>
        ) : undefined
      }
    >
      <div className="p-4">
      {/* A demo's week opens two days long; this says the rest is on its way. */}
      <DemoHistoryFillNotice compact className="mb-3" />
      {isError && (
        <ErrorState
          title="Volume unavailable"
          error={error}
          onRetry={onRetry}
          compact
        />
      )}
      {!isError && isVolumePending && <VolumeSkeleton />}
      {!isError && !isVolumePending && volumePointsLength === 0 && (
        // Two different facts, and the card used to report only the second.
        // A scan whose last bucket predates the window has months of history
        // and nothing here — that is a scan that stopped, the state the
        // failing-scan chip above exists to surface, not an empty project.
        // The drilldown carries a range selector, so it can show the rest.
        <div className="text-body-sm text-fg-tertiary">
          {projectTotalPath ? (
            <>
              No volume in the last {VOLUME_WINDOW_DAYS} days.{' '}
              <Link
                to={projectTotalPath} className="text-accent"
              >
                See this scan’s full history
              </Link>
            </>
          ) : (
            'No volume data yet.'
          )}
        </div>
      )}
      {volumePointsLength > 0 && (
        // The chart takes the rest of the row and scales to it. A fixed 320px
        // SVG beside the figure ran off the card on a phone, cutting off the
        // newest buckets, and left half of a wide card empty.
        <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
          <div
            role="group"
            aria-label={volumeHeadlineLabel(volumeSummary)}
            className="flex shrink-0 flex-col gap-px"
          >
            {/* The hero figure: the last 24 hours, not the newest bucket —
                a partial hour is not a meaningful total. Sans with
                tabular digits on the display step. */}
            <span className="flex items-baseline gap-2">
              <span className="tnum text-display font-semibold">
                {formatNumber(volumeSummary.last24h)}
              </span>
              {/* Says what it compares. A bare grey "−6%" under a signal row's
                  "+62%" read as a contradiction: that one is the newest
                  bucket against its expected value, this the whole day
                  against the day before. */}
              {volumeSummary.changePct != null && (
                <span className="tnum text-caption text-fg-tertiary">
                  {`${formatRatioDelta(volumeSummary.changePct)} vs prior 24h`}
                </span>
              )}
            </span>
            <span className="text-caption text-fg-tertiary">
              last 24h · chart covers {VOLUME_WINDOW_DAYS}d
            </span>
          </div>
          <div
            role="img"
            aria-label={volumeChartLabel(volumeCounts, volumeScanName)}
            className="min-w-[8rem] flex-1"
          >
            {/* Flagged buckets get the chart's anomaly marker, so the spike
                behind the Open signals figure is visible here too. */}
            <Sparkline
              data={volumeCounts}
              variant={chartStyle}
              width={320}
              height={48}
              responsive
              anomalyIdx={volumeSummary.lastAnomalyIdx}
            />
            {/* A time axis in words: where the line starts and its cadence,
                in place of "167 buckets". */}
            <div
              aria-hidden="true"
              className="mt-1 flex justify-between text-micro text-fg-tertiary"
            >
              <span>{volumeSummary.firstLabel}</span>
              <span>{volumeCadence ? `now · ${volumeCadence}` : 'now'}</span>
            </div>
            <span className="sr-only">
              Volume by bucket: {volumeCounts.map((c) => formatNumber(c)).join(', ')}.
            </span>
          </div>
        </div>
      )}
      </div>
    </Panel>
  )
}
