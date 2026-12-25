import { Link } from 'react-router-dom'
import { Activity } from 'lucide-react'
import { EmptyState } from '@/components/empty-state'
import { ConnectDataSourceButton, GoToScansButton } from '@/components/first-scan-actions'
import { Button } from '@/components/ui/button'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { formatNumber } from '@/lib/format'
import type { VerdictFilter } from './anomaliesHelpers'

/**
 * The monitoring-off state's one button. With a data source the next step is a
 * scan, set up and run on the Scans page ("Run a scan" promised a run the
 * button could not start); without one it is connecting a source, which only
 * an owner can do, so anyone else gets no button rather than one leading to a
 * page they cannot act on.
 */
function monitoringOffAction(slug: string, hasNoSource: boolean, canConnectSource: boolean) {
  if (!hasNoSource) return <GoToScansButton slug={slug} />
  return canConnectSource ? <ConnectDataSourceButton /> : undefined
}

export function AnomaliesEmptyState({
  slug,
  monitoringIsOff,
  hasNoSource,
  canConnectSource,
  hiddenTotal,
  showHiddenLabel,
  quietDemoVolumeHref,
  onShowHidden,
}: {
  slug: string | undefined
  monitoringIsOff: boolean
  hasNoSource: boolean
  canConnectSource: boolean
  hiddenTotal: number
  showHiddenLabel: string
  quietDemoVolumeHref: string | undefined
  onShowHidden: () => void
}) {
  return (
    <div className="flex flex-1 items-center justify-center">
      {monitoringIsOff ? (
        <EmptyState
          icon={Activity}
          title="Monitoring isn’t running yet"
          description={
            !hasNoSource
              ? 'Signals appear once a scan collects volume. Run one with Catalog + monitoring from Scans.'
              : canConnectSource
                ? 'Signals appear once a scan collects volume. Connect a data source and run a scan with Catalog + monitoring.'
                : 'Signals appear once a scan collects volume. An owner has to connect a data source first.'
          }
          // One way forward. Detection settings stays in the header: with
          // nothing collected there is nothing for it to tune yet.
          action={slug ? monitoringOffAction(slug, hasNoSource, canConnectSource) : undefined}
        />
      ) : (
        <EmptyState
          icon={Activity}
          title="No open signals right now"
          description="When detection flags a spike or drop against the learned baseline, it shows up here. Tune sensitivity in detection settings."
          action={
            hiddenTotal > 0 || quietDemoVolumeHref ? (
              <div className="flex flex-wrap items-center justify-center gap-2">
                {/* Everything open was muted or marked expected: say
                    so, and offer the way back to those verdicts. */}
                {hiddenTotal > 0 && (
                  <Button type="button" variant="outline" size="sm" onClick={onShowHidden}>
                    {showHiddenLabel}
                  </Button>
                )}
                {quietDemoVolumeHref && (
                  <ScenarioCoachMark
                    step="explore/visit-anomaly"
                    tag="No incident is open — open the volume chart"
                  >
                    <Button asChild variant="outline" size="sm">
                      <Link to={quietDemoVolumeHref}>Open the project&apos;s volume</Link>
                    </Button>
                  </ScenarioCoachMark>
                )}
              </div>
            ) : undefined
          }
        />
      )}
    </div>
  )
}

export function AnomaliesAllFilteredState({
  emptiedByVerdict,
  verdictFilter,
  verdictFilterLabel,
  scanHasNothingOpen,
  emptiedByScan,
  activeScanLabel,
  activePresetLabel,
  total,
  byMagnitudeLength,
  onClear,
}: {
  emptiedByVerdict: boolean
  verdictFilter: VerdictFilter
  verdictFilterLabel: string
  scanHasNothingOpen: boolean
  emptiedByScan: boolean
  activeScanLabel: string
  activePresetLabel: string
  total: number
  byMagnitudeLength: number
  onClear: () => void
}) {
  return (
    <div className="px-4 py-10">
      <EmptyState
        icon={Activity}
        title={
          emptiedByVerdict
            ? verdictFilter === 'needs'
              ? 'Every open signal has a verdict'
              : `No open signals marked ${verdictFilterLabel.toLowerCase()}`
            : scanHasNothingOpen
            ? `No open signals from ${activeScanLabel}`
            : emptiedByScan
              ? `Nothing in ${activeScanLabel} at this level`
              : `Nothing at the ${activePresetLabel.toLowerCase()} level`
        }
        description={
          emptiedByVerdict
            ? 'Clear the verdict filter to review the answered ones.'
            : scanHasNothingOpen
            ? 'A signal closes once the metric comes back to normal, so the ones an earlier run raised may already be gone.'
            : emptiedByScan
              ? 'Other scans still have open signals at this magnitude.'
              : 'Every open signal is smaller than this threshold. Lower the filter to see the smaller signals.'
        }
        action={
          <Button type="button" variant="outline" onClick={onClear}>
            {emptiedByVerdict
              ? `Show all verdicts (${formatNumber(total)})`
              : scanHasNothingOpen || emptiedByScan
              ? `Show all scans (${formatNumber(byMagnitudeLength || total)})`
              : `Show all ${formatNumber(total)}`}
          </Button>
        }
      />
    </div>
  )
}
