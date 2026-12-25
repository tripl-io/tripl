import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { SignalsHeldNotice } from '@/components/source-freshness/signals-held-notice'
import { useSourceFreshness } from '@/hooks/useSourceFreshness'
import { holdingItems } from '@/lib/sourceFreshness'
import { Settings2 } from 'lucide-react'
import { scansApi } from '@/api/scans'
import { ErrorState } from '@/components/error-state'
import { Panel } from '@/components/settings/kit'
import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { Button } from '@/components/ui/button'
import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import { RefreshFailedNotice, SectionSkeleton, StatValueSkeleton } from '@/components/states'
import { formatNumber } from '@/lib/format'
import { getMonitoringPath } from '@/lib/monitoring'
import { currentOrgSlug, getAlertingPath, projectPath } from '@/lib/navigation'
import {
  DEFAULT_MAGNITUDE_LEVEL,
  MAGNITUDE_PRESETS,
  type MagnitudeLevel,
  compareSignalsByMagnitude,
  relativeEffect,
} from '@/lib/signalMagnitude'
import { signalDirectionTone } from '@/lib/statusLexicon'
import { useExpandedSignals } from '@/hooks/useExpandedSignals'
import { useProjectDataSources } from '@/hooks/useProjectDataSources'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { useIsOwner } from '@/lib/permissions'
import { signalScopeLabel, unnamedScopeLabel } from '@/lib/signalScope'
import {
  signalRowKey,
  signalSeriesLookupKey,
  useSignalSeries,
} from '@/lib/monitoringSignalSeries'
import { VERDICT_OPTIONS } from '@/lib/signalVerdict'
import type { MonitoringSignal, SignalVerdictKind } from '@/types'
import { scansKey } from '@/lib/queryKeys'
import { pickCoachedIncident, pickCulpritIncident } from '@/demo/coachedIncident'
import { useDemoScenario } from '@/demo/demoScenarioContext'
import { VerdictSummary } from './anomalies/VerdictSummary'
import {
  countHiddenSignals,
  signalIncidentId,
  useSignalTriage,
} from './anomalies/signalTriage'
import { SignalVerdictDialog } from './anomalies/SignalVerdictDialog'
import { AnomaliesAllFilteredState, AnomaliesEmptyState } from './anomalies-parts/AnomaliesEmptyStates'
import { AnomaliesFilterBar } from './anomalies-parts/AnomaliesFilterBar'
import { AnomalyRow } from './anomalies-parts/AnomalyRow'
import {
  ALL_SCANS,
  ANOMALY_GRID,
  CATALOG_METRICS,
  DEFAULT_VERDICT_FILTER,
  facetKey,
  facetLabel,
  matchesVerdictFilter,
  toMagnitudeLevel,
  toVerdictFilter,
  type AnomalyCoachStep,
  type ScanNames,
  type VerdictFilter,
} from './anomalies-parts/anomaliesHelpers'

export default function AnomaliesPage() {
  const { slug } = useParams<{ slug: string }>()
  // Both facets live in the URL, not in component state, so a scan can hand its
  // own anomalies over — the "Signals added" counter on a scan run links to
  // `?scan=<id>` — and so opening a signal to investigate it and
  // pressing Back does not snap the magnitude filter back to Significant,
  // re-hiding 162 of 209 rows on acme-ios. The rows themselves are
  // links off this route, so that Back is the page's primary path, not an
  // incidental one. Same idiom as MetricsCatalog's `?kind=`; `replace` — a
  // filter flip is not a place the Back button should stop.
  const [searchParams, setSearchParams] = useSearchParams()
  const scanId = searchParams.get('scan') ?? ALL_SCANS
  const setScanId = (next: string) => {
    setSearchParams(
      (previous) => {
        const params = new URLSearchParams(previous)
        if (next === ALL_SCANS) params.delete('scan')
        else params.set('scan', next)
        return params
      },
      { replace: true },
    )
  }
  // Unlike `?scan=`, an unknown `?level=` degrades to the default rather than
  // being preserved: a magnitude that does not exist names no subset a run could
  // have produced, so there is nothing to keep faith with.
  const level = toMagnitudeLevel(searchParams.get('level'))
  const setLevel = (next: MagnitudeLevel) => {
    setSearchParams(
      (previous) => {
        const params = new URLSearchParams(previous)
        if (next === DEFAULT_MAGNITUDE_LEVEL) params.delete('level')
        else params.set('level', next)
        return params
      },
      { replace: true },
    )
  }

  // expanded: surface every flagged scope — project_total, each event_type and
  // each event — instead of collapsing an incident's fan-out into one total row.
  // Shared key with the top bar and Overview.
  // Each signal carries its own `scope_name`, so no catalog fetch is needed to
  // label the rows.
  const signalsQuery = useExpandedSignals(slug)
  // The verdict dialog and the signal it was opened for, held here: a row is
  // keyed on its bucket, so the next anomaly on a scope replaces the row.
  const [verdictTarget, setVerdictTarget] = useState<{
    slug: string
    signal: MonitoringSignal
    verdict: SignalVerdictKind
  } | null>(null)
  const triage = useSignalTriage(slug ?? '')
  // The held signal names the bucket; a refetched copy of it may since have been
  // routed into an incident. The held one stands in once the bucket is gone.
  const verdictSignal =
    verdictTarget &&
    (signalsQuery.data?.find(
      (candidate) => signalRowKey(candidate) === signalRowKey(verdictTarget.signal),
    ) ??
      verdictTarget.signal)

  // Scan names for the facet below. Shares the app-wide ['scans', slug] key, so
  // no extra request when the user has already opened a scan settings page.
  const scansQuery = useQuery({
    queryKey: scansKey(slug),
    queryFn: () => scansApi.list(slug!),
    enabled: !!slug,
    staleTime: 60_000,
  })
  const scanNames: ScanNames = new Map(
    (scansQuery.data ?? []).map((s) => [s.id, s.name]),
  )
  // With no data source in the project there is nothing to scan from, so
  // "Run a scan" opened a Scans page that could only send the reader on to
  // data sources. Connecting one is the first step then, and it is an owner's.
  const sourcesQuery = useProjectDataSources({ meta: SILENT_ERROR_META })
  const hasNoSource = sourcesQuery.isSuccess && (sourcesQuery.data ?? []).length === 0
  const canConnectSource = useIsOwner()
  // Scans whose source is late or overdue hold their drop signals (F16, #269);
  // the notice below says so, or this list reads quieter than the data is.
  const freshnessItems = useSourceFreshness(slug)

  // Muted and expected signals are left out of the list and every
  // count here, as they are from the bell, Overview and the sidebar badge;
  // `?hidden=1` brings them back, flagged, so a verdict can be reviewed or undone.
  const showHidden = searchParams.get('hidden') === '1'
  const setShowHidden = (next: boolean) => {
    setSearchParams(
      (previous) => {
        const params = new URLSearchParams(previous)
        if (next) params.set('hidden', '1')
        else params.delete('hidden')
        return params
      },
      { replace: true },
    )
  }
  const verdictFilter = toVerdictFilter(searchParams.get('verdict'))
  const setVerdictFilter = (next: VerdictFilter) => {
    setSearchParams(
      (previous) => {
        const params = new URLSearchParams(previous)
        if (next === DEFAULT_VERDICT_FILTER) params.delete('verdict')
        else params.set('verdict', next)
        return params
      },
      { replace: true },
    )
  }
  // Asking for one verdict asks for its signals, hidden or not: an "expected"
  // one is always hidden, and the filter would otherwise list nothing.
  const pickedVerdict = verdictFilter !== 'needs' && verdictFilter !== 'all'
  const allSignals = signalsQuery.data ?? []
  const hiddenTotal = countHiddenSignals(allSignals)
  const signals = showHidden || pickedVerdict ? allSignals : allSignals.filter((s) => !s.hidden)
  const total = signals.length
  // Verdict first: it decides which signals the page is about at all.
  const byVerdict = signals.filter((s) => matchesVerdictFilter(s, verdictFilter))
  // Row sparklines, one batched request beside the signals list rather than
  // inside its shared 30 s cache.
  const seriesQuery = useSignalSeries(slug, signalsQuery.data)
  const activePreset = MAGNITUDE_PRESETS.find((p) => p.id === level) ?? MAGNITUDE_PRESETS[0]
  const threshold = activePreset.minRelEffect
  const byMagnitude = byVerdict.filter((s) => relativeEffect(s) >= threshold)

  // Scan facet. Every signal already carries its scan_config_id, and
  // useExpandedSignals is one unfiltered GET shared with the bell and Overview,
  // so this narrows the array already in memory — no query parameter, no second
  // request, and no cache key that would fork from the other two readers.
  //
  // It exists because one scan drowns the others out by size, not by noise. On
  // acme-ios the legacy "Old events (iOS)" scan watches 2060 of the project's
  // 2497 events and supplied 136 of 207 open event-scope signals (65.7%) when
  // this was measured; earlier audit samples put it as high as 95%, so treat the
  // share as "most of the page, varying" rather than a fixed number. Its
  // per-scope firing rate is 6.6% against the live scan's 17.4% — it fires LESS
  // often per scope, so this is a denominator effect and there is nothing to fix
  // in detection. The live stream simply needs to be reachable.
  //
  // Which scans get an option comes from the unfiltered list, while the count on
  // each comes from the magnitude-filtered one. Deriving both from the filtered
  // list made raising the level delete the option the user was standing on,
  // silently resetting them to "all" and refilling the page with the very rows
  // they had just excluded.
  const countsAtLevel = new Map<string, number>()
  for (const signal of byMagnitude) {
    const key = facetKey(signal.scan_config_id)
    countsAtLevel.set(key, (countsAtLevel.get(key) ?? 0) + 1)
  }
  const scanTotals = new Map<string, number>()
  for (const signal of byVerdict) {
    const key = facetKey(signal.scan_config_id)
    scanTotals.set(key, (scanTotals.get(key) ?? 0) + 1)
  }
  // `?scan=` naming a real scan with nothing open is the ordinary case, not a
  // dead link: a run from last week reports "Raised 2 anomaly signals", links
  // here, and by now both have closed. Dropping the filter then answers a
  // question nobody asked — a full list of some OTHER scan's anomalies, with no
  // control showing that a filter was discarded.
  //
  // So the selection survives for any scan this project has, and only an id the
  // project does not have falls back to "all". While the scan list is still in
  // flight nothing is known to be missing, so the selection is kept then too
  // rather than flipped to "all" and back.
  const scanIsInProject =
    scanId === CATALOG_METRICS || scanNames.has(scanId) || !scansQuery.data
  const activeScanId = scanTotals.has(scanId) || scanIsInProject ? scanId : ALL_SCANS
  // Narrowed to the scan facet when one is picked; catalog metrics have no
  // scan source, so they hold nothing.
  const heldScans =
    activeScanId === CATALOG_METRICS
      ? []
      : holdingItems(freshnessItems, activeScanId === ALL_SCANS ? null : [activeScanId])
  const scanOptions = [...scanTotals.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([id]) => ({
      id,
      label: `${facetLabel(id, scanNames)} ${countsAtLevel.get(id) ?? 0}`,
    }))
  // A kept selection with nothing open still needs its own option, or the
  // control would render with no segment active and the page would look like it
  // had lost track of what the user asked for.
  if (activeScanId !== ALL_SCANS && !scanTotals.has(activeScanId)) {
    scanOptions.push({ id: activeScanId, label: `${facetLabel(activeScanId, scanNames)} 0` })
  }

  // Magnitude first, then scan, then rank biggest first — by relative effect,
  // as Overview and the bell do, with |z| only breaking ties. Ranking by |z|
  // alone let quiet-scope noise lead this list while Overview led with a
  // different anomaly.
  const filtered =
    activeScanId === ALL_SCANS
      ? byMagnitude
      : byMagnitude.filter((s) => facetKey(s.scan_config_id) === activeScanId)
  const sorted = [...filtered].sort(compareSignalsByMagnitude)
  // The demo scenario's anomaly step points at one row: the newest open
  // incident that opens a drilldown — the demo warehouse injects one a day, so
  // there is no single seeded row to name. Picked from the rows on screen, so
  // the ring lands on one the visitor can see. The coach mark itself stays
  // quiet outside a demo.
  // "Find what broke" needs an incident whose change one slice explains, so
  // its next step has a slice to show; it falls back to the newest one. Its
  // later steps name this row as their way back to the drilldown.
  const demoStep = useDemoScenario().step.id
  const anomalyCoachStep: AnomalyCoachStep = demoStep.startsWith('find-what-broke/')
    ? 'find-what-broke/open-mismatch'
    : 'explore/visit-anomaly'
  const coachedSignal =
    anomalyCoachStep === 'find-what-broke/open-mismatch'
      ? (pickCulpritIncident(sorted) ?? pickCoachedIncident(sorted))
      : pickCoachedIncident(sorted)
  // What "Show hidden" would bring back into THIS view: hidden signals that pass
  // the magnitude level and scan facet. Counting the whole list offered rows the
  // filters would then keep out. `hiddenTotal` (unfiltered) still decides
  // whether anything is hidden at all.
  const hiddenInView = pickedVerdict
    ? 0
    : countHiddenSignals(
        allSignals.filter(
          (s) =>
            matchesVerdictFilter(s, verdictFilter)
            && relativeEffect(s) >= threshold
            && (activeScanId === ALL_SCANS || facetKey(s.scan_config_id) === activeScanId),
        ),
      )
  // No number when every hidden signal is outside the filters: the empty state
  // still offers the way back, and a "(0)" would read as "nothing is hidden".
  const showHiddenLabel =
    hiddenInView > 0 ? `Show hidden (${formatNumber(hiddenInView)})` : 'Show hidden'
  const visibleCount = filtered.length
  const hiddenCount = total - visibleCount
  // Split so the subtitle can name the filter responsible for each omission.
  const otherVerdictCount = total - byVerdict.length
  const belowLevelCount = byVerdict.length - byMagnitude.length
  const otherScansCount = byMagnitude.length - visibleCount
  // Rollup counts reflect what's actually shown (the filtered set).
  const spikes = filtered.filter((s) => s.direction === 'spike').length
  const drops = filtered.filter((s) => s.direction === 'drop').length
  // Loaded with nothing open at all — distinct from loading, from the error
  // state, and from "hidden by the filter" (which keeps the panel + control).
  const isEmpty = !!signalsQuery.data && total === 0
  // A demo between incidents has nothing for the anomaly step to point at; it
  // offers the project's volume chart instead, the drilldown an incident would
  // have opened, so the step still has a way forward.
  const demoScenario = useDemoScenario()
  const volumeScanId = (scansQuery.data ?? []).find((scan) => scan.interval)?.id
  const quietDemoVolumeHref =
    demoScenario.available && slug && volumeScanId
      ? getMonitoringPath(slug, { scope_type: 'project_total', scope_ref: volumeScanId })
      : undefined
  // Signals exist, but the current filters hide every one.
  const allFiltered = !isEmpty && total > 0 && visibleCount === 0
  // Which filter emptied the list decides which one the hint offers to drop.
  // The verdict filter first: with every open signal answered, lowering the
  // magnitude or widening the scan cannot bring a row back.
  const emptiedByVerdict = allFiltered && byVerdict.length === 0
  const emptiedByScan = allFiltered && !emptiedByVerdict && byMagnitude.length > 0
  // ...and "this scan has nothing open at ALL" is not "nothing at this level":
  // lowering the magnitude filter cannot help, and the user arrived from a run
  // that counted signals which have since closed. Say that instead.
  const scanHasNothingOpen =
    allFiltered
    && !emptiedByVerdict
    && activeScanId !== ALL_SCANS
    && (scanTotals.get(activeScanId) ?? 0) === 0
  const verdictFilterLabel =
    verdictFilter === 'needs'
      ? 'Needs verdict'
      : VERDICT_OPTIONS.find((option) => option.verdict === verdictFilter)?.label ?? 'All'
  const activeScanLabel =
    activeScanId === CATALOG_METRICS ? 'Catalog metrics' : (scanNames.get(activeScanId) ?? 'this scan')
  // Nothing open AND nothing that could ever open anything: no scan collects
  // volume on a schedule (a Catalog only scan has no interval). The reassuring
  // "No anomalies right now" was a false all-clear for a project that has not
  // started monitoring. Decided only once the scan list has loaded.
  const monitoringIsOff =
    isEmpty && hiddenTotal === 0 && scansQuery.isSuccess && !(scansQuery.data ?? []).some((scan) => scan.interval)
  // First load: a skeleton of the stat strip and the table, never zeros.
  const isFirstLoad = signalsQuery.isPending

  return (
    <PageContainer
      className={isEmpty ? 'flex min-h-[calc(100vh-7rem)] flex-col gap-6 space-y-0 pb-0' : undefined}
    >
      <PageHeader
        eyebrow="Quality"
        title="Anomalies"
        // Two queues that looked alike: say which one owes work.
        description={
          slug ? (
            <>
              Signals are the changes in volume (spikes and drops) detection found. Give each a verdict from its row’s
              menu; the ones an alert rule routed to your team are incidents in{' '}
              <Link to={getAlertingPath(slug)} className="text-accent">
                Alerts
              </Link>
              .
            </>
          ) : undefined
        }
        actions={
          slug ? (
            <Button asChild variant="outline" size="sm">
              <Link to={projectPath(currentOrgSlug(), slug, '/settings/monitoring')} className="no-underline">
                <Settings2 aria-hidden="true" />
                Detection settings
              </Link>
            </Button>
          ) : undefined
        }
      />

      {slug && <SignalsHeldNotice slug={slug} items={heldScans} />}

      <RefreshFailedNotice queries={[signalsQuery]} what="signals" />

      {/* Rollup */}
      {isFirstLoad ? (
        <SectionSkeleton variant="table" rows={5} label="Loading signals…" />
      ) : signalsQuery.isLoadingError ? (
        <ErrorState
          title="Signals unavailable"
          error={signalsQuery.error}
          onRetry={() => {
            void signalsQuery.refetch()
          }}
          compact
        />
      ) : isEmpty ? null : (
        // Hidden while nothing is open: three zeros over the empty state say
        // nothing, whether monitoring is off or the list is clear.
        <MiniStatStrip boxed>
          {/* Neutral at zero, not green: an empty list is not praise.
              A pending value is a skeleton, never a "0". */}
          <MiniStat
            label="Open signals"
            value={signalsQuery.data ? formatNumber(visibleCount) : <StatValueSkeleton />}
            tone={visibleCount > 0 ? 'danger' : 'neutral'}
            pulse={visibleCount > 0}
            delta={
              signalsQuery.data && hiddenCount > 0 ? `of ${formatNumber(total)}` : undefined
            }
          />
          {/* `valueTone`, not `tone`: these carry no delta, and `tone` paints
              only the delta — so the emphasis never rendered. */}
          <MiniStat
            label="Spikes"
            value={signalsQuery.data ? formatNumber(spikes) : <StatValueSkeleton />}
            valueTone={spikes > 0 ? signalDirectionTone('spike') : 'neutral'}
          />
          <MiniStat
            label="Drops"
            value={signalsQuery.data ? formatNumber(drops) : <StatValueSkeleton />}
            valueTone={drops > 0 ? signalDirectionTone('drop') : 'neutral'}
          />
        </MiniStatStrip>
      )}

      <VerdictSummary slug={slug} />

      {/* Signals table — or a centered empty state when nothing is firing */}
      {!signalsQuery.isLoadingError && !isFirstLoad &&
        (isEmpty ? (
          <AnomaliesEmptyState
            slug={slug}
            monitoringIsOff={monitoringIsOff}
            hasNoSource={hasNoSource}
            canConnectSource={canConnectSource}
            hiddenTotal={hiddenTotal}
            showHiddenLabel={showHiddenLabel}
            quietDemoVolumeHref={quietDemoVolumeHref}
            onShowHidden={() => setShowHidden(true)}
          />
        ) : (
          <Panel
            title="Signals"
            // The "N of M open" count is the stat strip's; saying it again here
            // made one number appear three times. Only what the filters hide.
            subtitle={
              signalsQuery.data
                ? hiddenCount > 0
                  ? `Not shown: ${[
                      otherVerdictCount > 0
                        ? verdictFilter === 'needs'
                          ? `${otherVerdictCount} with a verdict`
                          : `${otherVerdictCount} with another verdict`
                        : null,
                      belowLevelCount > 0
                        ? `${belowLevelCount} below ${activePreset.label.toLowerCase()}`
                        : null,
                      otherScansCount > 0 ? `${otherScansCount} in other scans` : null,
                    ]
                      .filter(Boolean)
                      .join(' · ')}`
                  : undefined
                : undefined
            }
            right={
              <AnomaliesFilterBar
                hiddenInView={hiddenInView}
                showHidden={showHidden}
                showHiddenLabel={showHiddenLabel}
                onToggleShowHidden={() => setShowHidden(!showHidden)}
                verdictFilter={verdictFilter}
                onVerdictFilterChange={setVerdictFilter}
                scanOptions={scanOptions}
                activeScanId={activeScanId}
                onScanIdChange={setScanId}
                level={level}
                onLevelChange={setLevel}
              />
            }
          >
            {allFiltered ? (
              <AnomaliesAllFilteredState
                emptiedByVerdict={emptiedByVerdict}
                verdictFilter={verdictFilter}
                verdictFilterLabel={verdictFilterLabel}
                scanHasNothingOpen={scanHasNothingOpen}
                emptiedByScan={emptiedByScan}
                activeScanLabel={activeScanLabel}
                activePresetLabel={activePreset.label}
                total={total}
                byMagnitudeLength={byMagnitude.length}
                onClear={() => {
                  if (emptiedByVerdict) {
                    setVerdictFilter('all')
                    return
                  }
                  if (!scanHasNothingOpen && !emptiedByScan) {
                    setLevel('all')
                    return
                  }
                  setScanId(ALL_SCANS)
                  // Nothing open here at any level and nothing above the
                  // threshold elsewhere either — clearing one filter would
                  // hand back a second empty page.
                  if (byMagnitude.length === 0) setLevel('all')
                }}
              />
            ) : (
              <div>
                <div role="table" aria-label="Anomaly signals">
                  <div role="rowgroup">
                    {/* No header row on phones: each row is a two-line card
                        there, and every cell reads on its own. */}
                    <div
                      role="row"
                      className={`${ANOMALY_GRID} hidden border-b py-2 micro-label sm:grid border-border-subtle text-fg-tertiary`}
                    >
                      <span role="columnheader">Anomaly</span>
                      <span role="columnheader">Trend</span>
                      <span role="columnheader" className="text-right">Change</span>
                      <span role="columnheader" className="text-right">Actual / expected</span>
                      {/* The cell leads with the bucket's absolute START (its
                          tooltip says so) and adds when the detector found it:
                          one absolute and one relative time, not two relative
                          ones that read as a contradiction. */}
                      <span role="columnheader" className="text-right">When</span>
                      <span role="columnheader">
                        <span className="sr-only">Actions</span>
                      </span>
                    </div>
                  </div>
                  <div role="rowgroup">
                    {sorted.map((signal) => (
                      <AnomalyRow
                        // Scan id too: a legacy and a live scan watching the
                        // same event open one signal each on the same bucket,
                        // and the three-part key collided.
                        key={signalRowKey(signal)}
                        slug={slug}
                        signal={signal}
                        series={seriesQuery.byKey.get(signalSeriesLookupKey(signal))}
                        seriesPending={
                          seriesQuery.isPending ||
                          (seriesQuery.isPlaceholderData &&
                            !seriesQuery.byKey.has(signalSeriesLookupKey(signal)))
                        }
                        coached={signal === coachedSignal}
                        coachStep={anomalyCoachStep}
                        onPickVerdict={(picked, verdict) => {
                          if (slug) setVerdictTarget({ slug, signal: picked, verdict })
                        }}
                      />
                    ))}
                  </div>
                </div>
              </div>
            )}
          </Panel>
        ))}

      {verdictTarget && verdictSignal && verdictTarget.slug === slug && (
        <SignalVerdictDialog
          verdict={verdictTarget.verdict}
          bucket={verdictSignal.bucket}
          scopeLabel={signalScopeLabel(verdictSignal) ?? unnamedScopeLabel(verdictSignal)}
          routed={signalIncidentId(verdictSignal) !== null}
          pending={triage.isPending}
          onClose={() => setVerdictTarget(null)}
          onConfirm={({ expectedReason, note }) =>
            triage.run(
              verdictSignal,
              { kind: 'verdict', verdict: verdictTarget.verdict, expectedReason, note },
              () => setVerdictTarget(null),
            )
          }
        />
      )}
    </PageContainer>
  )
}
