import { useContext } from 'react'
import { useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Database } from 'lucide-react'
import { activityApi } from '@/api/activity'
import { useActivityRailInline } from '@/components/activity-rail-store'
import { ApiError } from '@/api/client'
import { dataSourcesApi } from '@/api/dataSources'
import { eventMetricsApi } from '@/api/eventMetrics'
import NotFoundPage from '@/pages/NotFoundPage'
import { ErrorState } from '@/components/error-state'
import { AuthContext } from '@/components/auth-context'
import { NewcomerCard } from '@/components/newcomer-card'
import { FirstWordsCard } from '@/components/first-words-card'
import { OverviewStartHere } from '@/components/overview-start-here'
import { alertingApi } from '@/api/alerting'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { buildStartHere, pickTopIncident, type StartHereAction } from '@/lib/startHere'
import { OnboardingChecklist } from '@/components/onboarding-checklist'
import { useOnboardingChecklistVisible } from '@/components/onboarding-visibility'
import { countRealSources, hasExecutedScanJob } from '@/components/onboarding-utils'
import { DemoWelcomePanel } from '@/demo/DemoWelcomePanel'
import { OverviewPlanHealthPanel } from './OverviewPlanHealthPanel'
import { OverviewBuckets } from './OverviewBuckets'
import { OverviewFirstScan } from './OverviewFirstScan'
import { OverviewMine } from './OverviewMine'
import { OverviewWaitingOnYou } from './OverviewWaitingOnYou'
import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { EmptyState } from '@/components/empty-state'
import { ConnectDataSourceButton } from '@/components/first-scan-actions'
import { useTheme } from '@/components/theme-provider'
import { useCanWriteProject, useIsOwner } from '@/lib/permissions'
import { useOnboardingDismissed } from '@/lib/onboardingDismissal'
import { useNewcomerDismissed } from '@/lib/newcomerDismissal'
import { useWelcomeDismissed } from '@/demo/welcomeDismissal'
import { metricCadence } from '@/lib/metricFormat'
import { dataSourceLastSeenAt } from '@/lib/statusLexicon'
import { getMonitoringPath } from '@/lib/monitoring'
import { selectSignificantSignals } from '@/lib/signalMagnitude'
import { useExpandedSignals } from '@/hooks/useExpandedSignals'
import { useNow } from '@/hooks/useNow'
import { useSourceFreshness } from '@/hooks/useSourceFreshness'
import { holdingItems } from '@/lib/sourceFreshness'
import { useLiveTimeRange } from '@/hooks/useLiveTimeRange'
import { useActiveBranchId } from '@/hooks/useBranch'
import { useAdaptiveRefetchInterval } from '@/realtime/streamContext'
import {
  activityPreviewKey,
  dataSourcesKey,
  overviewKpiSeriesKey,
  overviewTopEventsKey,
  overviewVolumeKey,
  projectQueryOptions,
  startHereIncidentsKey,
} from '@/lib/queryKeys'
import { OverviewKpiStrip } from './overview-parts/OverviewKpiStrip'
import { OverviewActivityPanel, OverviewSourceHealthPanel } from './overview-parts/OverviewSecondaryCards'
import { OverviewStatus } from './overview-parts/OverviewStatus'
import { OverviewTopEventsPanel } from './overview-parts/OverviewTopEventsPanel'
import { OverviewVolumePanel } from './overview-parts/OverviewVolumePanel'
import {
  ACTIVITY_LIMIT,
  VOLUME_WINDOW_DAYS,
  VOLUME_WINDOW_MS,
  newcomerRoleFor,
  sourceHealth,
  summarizeVolume,
} from './overview-parts/overviewHelpers'

export default function OverviewPage() {
  const { slug } = useParams<{ slug: string }>()
  const { chartStyle } = useTheme()
  // Adaptive fallback cadence: the live stream refreshes signals/activity via the
  // invalidation map, so poll only while the stream is unavailable.
  const refetchInterval = useAdaptiveRefetchInterval({ activeMs: 60_000 })

  // On a working branch the plan KPIs (active, implemented, in review) count
  // that branch's events, like the lists beside them.
  const branchId = useActiveBranchId()
  const projectQuery = useQuery({
    ...projectQueryOptions(slug, branchId),
    enabled: !!slug,
  })
  // A live bound rather than a mount-time snapshot, so a long-open tab keeps
  // asking for the current 7 days.
  const volumeRange = useLiveTimeRange(VOLUME_WINDOW_MS)
  // The project query is the single authority on whether the slug exists. Gate
  // every project-scoped widget query on its success so they never fan out
  // 404s against a nonexistent project.
  const volumeQuery = useQuery({
    // The window length is in the key but its moving bounds are NOT: every
    // refetch reads the live range, while keying on `to` would mint a fresh
    // cache entry — and drop the card back to its skeleton — every five
    // minutes. Same split as MonitoringDetailPage's metricsQuery.
    queryKey: overviewVolumeKey(slug, VOLUME_WINDOW_DAYS),
    queryFn: () => eventMetricsApi.getProjectTotalMetrics(slug!, volumeRange),
    enabled: !!slug && projectQuery.isSuccess,
    staleTime: 60_000,
  })
  const topEventsQuery = useQuery({
    queryKey: overviewTopEventsKey(slug),
    queryFn: () => eventMetricsApi.getTopEvents(slug!, { windowHours: 48, limit: 6 }),
    enabled: !!slug && projectQuery.isSuccess,
    staleTime: 60_000,
  })
  const kpiSeriesQuery = useQuery({
    queryKey: overviewKpiSeriesKey(slug),
    queryFn: () => eventMetricsApi.getOverviewKpiSeries(slug!, 14),
    enabled: !!slug && projectQuery.isSuccess,
    staleTime: 60_000,
  })
  // Expanded (all scopes, incident children tagged) so the headline count matches
  // the sidebar badge and the Anomalies page rather than only project-total /
  // event-type incidents. Shared key with the top bar and
  // the Anomalies page.
  const signalsQuery = useExpandedSignals(slug, { enabled: projectQuery.isSuccess })
  // With the rail open inline beside the page, the page's own "Recent activity"
  // panel listed the same items a second time, side by side. The
  // panel steps aside while the rail is there and comes back when it closes.
  const railShowsActivity = useActivityRailInline()
  const activityQuery = useQuery({
    // Its own key under the rail's: the two asked for different page sizes
    // under ONE key, so whichever fetched last set the length of both lists.
    queryKey: activityPreviewKey(slug, ACTIVITY_LIMIT),
    queryFn: () => activityApi.list({ slug, limit: ACTIVITY_LIMIT }),
    enabled: !!slug && projectQuery.isSuccess && !railShowsActivity,
    staleTime: 30_000,
    refetchInterval,
  })
  // The newest open incidents, so Start here can name the one to open first.
  // Under the inbox prefix: every inbox invalidation refreshes it. A failure
  // leaves the generic "Triage N" action in place.
  const openIncidentCount = projectQuery.data?.summary?.open_incident_count ?? 0
  const topIncidentsQuery = useQuery({
    meta: SILENT_ERROR_META,
    queryKey: startHereIncidentsKey(slug),
    queryFn: () => alertingApi.listInbox(slug!, { status: 'open', limit: 50 }),
    enabled: !!slug && projectQuery.isSuccess && openIncidentCount > 0,
    staleTime: 30_000,
    refetchInterval,
  })
  const sourcesQuery = useQuery({
    queryKey: dataSourcesKey(),
    queryFn: dataSourcesApi.list,
  })
  // Per-scan source freshness (F16, #269): a late source or an overdue scan
  // is a Source health fact, and it explains a quiet drop column.
  const freshnessItems = useSourceFreshness(slug)
  const lateScans = holdingItems(freshnessItems)

  const summary = projectQuery.data?.summary
  const projectId = projectQuery.data?.id
  const volumePoints = volumeQuery.data?.data ?? []
  const volumeCounts = volumePoints.map((p) => p.count)
  const topEvents = topEventsQuery.data ?? []
  const maxTopVolume = topEvents.reduce((m, e) => Math.max(m, e.total_count), 0)
  // Match the AnomaliesPage default "Significant" view so the "Open signals"
  // headline, the sidebar badge (monitoring_signal_count) and the Anomalies page
  // all report the same count. Sorted biggest-effect-first so
  // the "Changed sharply" bucket previews the top anomalies.
  const signals = selectSignificantSignals(signalsQuery.data)
  const activity = activityQuery.data ?? []
  // Scope the Source-health rail to this project: workspace-global sources
  // (project_id == null) plus sources owned by the current project. Without this
  // a demo project's project-scoped synthetic source leaks into unrelated
  // projects. Falls back to the full list until the project loads.
  const allSources = sourcesQuery.data ?? []
  const sources = projectId
    ? allSources.filter((s) => s.project_id == null || s.project_id === projectId)
    : allSources

  // Failing or stale sources (a source never tested is not a warning, it is new).
  const now = useNow(60_000)
  const attentionSources = sources
    .filter((source) => {
      const { tone } = sourceHealth(source, now)
      return tone === 'danger' || tone === 'warning'
    })
    .map((source) => ({
      id: source.id,
      name: source.name,
      failed: source.last_test_status === 'failed',
      lastSeenAt: dataSourceLastSeenAt(source),
    }))

  // Source health lists attention sources first (danger, then warning), stable by name.
  const toneRank: Record<string, number> = { danger: 0, warning: 1 }
  // Each source's tone is read once, not twice per comparison.
  const sortedSources = sources
    .map((source) => ({ source, rank: toneRank[sourceHealth(source).tone] ?? 2 }))
    .sort((a, b) => a.rank - b.rank || a.source.name.localeCompare(b.source.name))
    .map((entry) => entry.source)

  // "Open signals" comes from the SAME array the "Changed sharply" bucket renders —
  // now the significant, all-scope signals — so the headline equals the sidebar
  // badge (monitoring_signal_count) and the Anomalies page.
  const signalCount = signals.length
  const startHereActions = buildStartHere({
    attentionSources,
    now,
    failingScans: summary?.failing_scan_config_count ?? 0,
    failingDestinations: summary?.failing_alert_destination_count ?? 0,
    openIncidents: summary?.open_incident_count ?? 0,
    topIncident: pickTopIncident(topIncidentsQuery.data?.items),
    incidentsChecked: topIncidentsQuery.data?.items.length,
    incidentsLoading: topIncidentsQuery.isPending && topIncidentsQuery.fetchStatus !== 'idle',
    significantSignals: signalCount,
    reviewCount: summary?.review_pending_event_count ?? 0,
  })
  const reviewCount = summary?.review_pending_event_count ?? 0
  // Events CREATED per day (main branch) — NOT a history of the "Active events"
  // stat beside it. The series was captioned "Active trend" / "Active events by
  // day" while a single day could exceed the whole active catalog (4,618 on a
  // project with 2,413 active events); the caption now says what the numbers are.
  const newEventsSeries = kpiSeriesQuery.data?.new_events ?? []
  // The volume card charts ONE scan config (summing every scan double-counts the
  // events a legacy/backfill scan also collected), so it names that scan instead
  // of claiming to be the project total.
  const volumeScanName = volumeQuery.data?.scan_config_name ?? null
  // Present exactly when a scan config was resolved, which is what separates
  // "this scan collected nothing in the window" from "nothing collects at all"
  // — the backend returns a bare empty series with no scan id in the second
  // case (metrics_service.get_project_total_metrics).
  const volumeScanConfigId = volumeQuery.data?.scan_config_id ?? null
  // `isPending`, not `isLoading`: while the query waits on the projectQuery gate
  // it is pending but NOT fetching, so an `isLoading` check let the card claim
  // "No volume data yet." before it had even asked.
  // With no project there is nothing the gated panels could have asked, so
  // none of them may report "no data"; "Home unavailable" speaks for them.
  const projectUnavailable = projectQuery.isLoadingError
  const isVolumePending = volumeQuery.isPending && !projectUnavailable
  // Same for every project-gated panel: pending-and-waiting is still pending.
  const isSignalsPending = signalsQuery.isPending && !projectUnavailable
  const isTopEventsPending = topEventsQuery.isPending && !projectUnavailable
  // The card's headline: the last 24 hours against the 24 before, not the
  // newest (partial) bucket, and a caption in dates rather than "167 buckets".
  const volumeSummary = summarizeVolume(volumePoints)
  const volumeInterval = volumeQuery.data?.interval
  const volumeCadence = metricCadence(volumeInterval)
  const projectTotalPath = volumeScanConfigId
    ? getMonitoringPath(slug!, { scope_type: 'project_total', scope_ref: volumeScanConfigId })
    : null
  // Nothing to show below the checklist yet: no active event and no source.
  // Five empty panels of chrome competed with the checklist that does teach,
  // so the page shows one empty state instead.
  const isBlankProject =
    !!summary && summary.active_event_count === 0 && sourcesQuery.isSuccess && sources.length === 0
  // The blank project's own "Connect a data source" button only when the
  // getting-started checklist above is not already offering it as step 1. The
  // checklist shows for anyone who can write here until it is dismissed, so
  // for an owner that is once they have dismissed it. Subscribed, not read
  // once: dismissing the checklist re-renders this page, so the button shows
  // the moment the checklist goes.
  const canWriteHere = useCanWriteProject()
  // The owner of the organization the app acts in, not of the default one.
  const isOrgOwner = useIsOwner()
  const checklistDismissed = useOnboardingDismissed(slug, projectQuery.data?.id)
  const offerConnectSource =
    isOrgOwner && (!canWriteHere || (!!slug && checklistDismissed))
  // The first screen by role. Whoever manages the project (an owner or admin
  // of the organization, or the person who created it) set it up and keeps
  // the getting-started checklist. An editor or a viewer landed in a project
  // someone else configured: they get the newcomer card, which says who they
  // are here and who to ask, in place of a setup list that is not theirs.
  // Read off the project this page loaded, so the card and the checklist
  // never disagree with the header above them.
  const authUser = useContext(AuthContext)?.user
  const newcomerRole = newcomerRoleFor(authUser, projectQuery.data)
  // The checklist is the page's one next-step owner for a manager; the empty
  // state below points at it instead of repeating its first step.
  const demoWelcomeDismissed = useWelcomeDismissed(slug ?? '')
  const newcomerDismissed = useNewcomerDismissed(projectQuery.data?.id, authUser?.id)
  const demoWelcomeShown = !!projectQuery.data?.is_demo && !demoWelcomeDismissed
  const checklistVisible = useOnboardingChecklistVisible(
    slug ?? '',
    projectQuery.data?.id,
    summary,
    countRealSources(sources),
    projectQuery.data?.is_demo,
  )
  const newcomerShown = !!slug && !!newcomerRole && !!projectQuery.data && !newcomerDismissed
  // One onboarding block at a time: the demo welcome, else the newcomer card,
  // else (for managers) the checklist. The six words are the quietest of them
  // and wait until the others (including the checklist) are gone, so Home does not open on a stack.
  const showNewcomer = newcomerShown && !demoWelcomeShown
  const showFirstWords = !!slug && !demoWelcomeShown && !newcomerShown && !(checklistVisible && !newcomerRole)
  const checklistShown =
    !!slug && !newcomerRole && !projectQuery.data?.is_demo && canWriteHere && !checklistDismissed
  // Right after the first scan, while the checklist is still up: the counts
  // and the 30-day fill-in sit above it. Not in a demo (its welcome panel
  // covers this, and its history is generated in full) and not for a newcomer.
  const showFirstScan =
    !!slug &&
    !newcomerRole &&
    !projectQuery.data?.is_demo &&
    checklistVisible &&
    !!summary &&
    hasExecutedScanJob(summary) &&
    // Counts of a scan that failed or is still running compare nothing.
    summary.latest_scan_job?.status === 'completed'
  // When the project summary failed, the source row still shows (the other
  // counts default to 0): a failing source must not lose its warning because
  // another request failed. The signals query is gated on the project, so it
  // never settles in that case and is not waited on.
  const showStartHere = Boolean(
    slug &&
      !isBlankProject &&
      sourcesQuery.isSuccess &&
      (summary
        ? signalsQuery.data || signalsQuery.isError
        : projectQuery.isError && attentionSources.length > 0),
  )
  // The status line leaves out each clause whose Start here action is on screen
  // (the action names the same count), so Home does not say it twice. With
  // Start here hidden, or an action cut by START_HERE_MAX, the clause stays.
  const startHereCovered: ReadonlySet<StartHereAction['id']> = new Set(
    showStartHere ? startHereActions.map((action) => action.id) : [],
  )

  // A nonexistent slug is a 404 on the project query itself: replace the whole
  // widget grid with the app's full-page not-found. Non-404 project
  // failures (500/503) keep the compact KPI-strip ErrorState below so a transient
  // outage is not misreported as a missing project.
  if (projectQuery.error instanceof ApiError && projectQuery.error.status === 404) {
    return <NotFoundPage />
  }

  return (
    <PageContainer>
      {/* Header. No eyebrow: Home is one of the sidebar's main pages, which
          sit under no heading, and the project name is the top bar's. The
          title is "Home", what the nav calls the project home; "Live
          activity" named it after one of its cards, and "Overview" did not
          say it was where you start. The one-line
          status under it answers "is everything OK?" before any panel. */}
      <PageHeader
        title="Home"
        description={
          slug && summary && !isBlankProject ? (
            <OverviewStatus
              slug={slug}
              openIncidents={summary.open_incident_count}
              failingScans={summary.failing_scan_config_count}
              failingDestinations={summary.failing_alert_destination_count ?? 0}
              covered={startHereCovered}
            />
          ) : undefined
        }
      />

      {/* A freshly-created demo lands here (not Events): orient the user and
          launch the tour before anything else below the title. */}
      {projectQuery.data?.is_demo && <DemoWelcomePanel project={projectQuery.data} />}

      {/* For a newcomer (an editor or a viewer): who they are here, who to
          ask, and three ways in. Dismissible per person. */}
      {showNewcomer && slug && newcomerRole && projectQuery.data && (
        <NewcomerCard
          slug={slug}
          projectId={projectQuery.data.id}
          projectName={projectQuery.data.name}
          role={newcomerRole}
        />
      )}

      {showFirstScan && slug && (
        <OverviewFirstScan
          slug={slug}
          branchId={branchId}
          scanConfigId={summary?.latest_scan_job?.scan_config_id ?? null}
        />
      )}

      {/* Guided first-run checklist for whoever manages the project — a
          "start here": connect a source, run a scan, review what it imported,
          set up alerting (#250). Self-derives done-state from REAL project
          data, is dismissible, and auto-hides once complete. Synthetic demo
          sources are excluded from the "connect a source" step. */}
      {slug && !newcomerRole && (
        <OnboardingChecklist
          slug={slug}
          projectId={projectQuery.data?.id}
          summary={summary}
          sourceCount={countRealSources(sources)}
          isDemo={projectQuery.data?.is_demo}
        />
      )}

      {/* Words first, then what to do: the numbers below are written in them. */}
      {showFirstWords && slug && <FirstWordsCard slug={slug} />}

      {/* Three prioritised actions from the project's own state, so the
          numbers below are not an unordered wall. Waits for the data it is
          derived from rather than showing a partial list that then reshuffles. */}
      {showStartHere && <OverviewStartHere slug={slug!} actions={startHereActions} />}

      {isBlankProject ? (
        <EmptyState
          icon={Database}
          title="Home fills in after your first scan"
          description={
            checklistShown
              ? 'Follow the checklist above. Volume, top events, anomalies and source health then show up here.'
              : 'Connect a data source and run a scan. Volume, top events, anomalies and source health then show up here.'
          }
          action={
            offerConnectSource ? <ConnectDataSourceButton /> : undefined
          }
        />
      ) : (
      <>
      {/* KPI strip. The exception tiles link where the work is. */}
      {projectQuery.isError ? (
        <ErrorState
          title="Home unavailable"
          error={projectQuery.error}
          onRetry={() => {
            void projectQuery.refetch()
          }}
          compact
        />
      ) : (
        <OverviewKpiStrip
          slug={slug}
          summary={summary}
          reviewCount={reviewCount}
          hasSignalsData={Boolean(signalsQuery.data)}
          signalsIsError={signalsQuery.isError}
          signalCount={signalCount}
          newEventsSeries={newEventsSeries}
          chartStyle={chartStyle}
        />
      )}

      {/* Where the plan and the warehouse disagree, first: undocumented,
          missing, changed sharply. Each count is its full list's total. The
          capped list of open signals that sat under the KPIs is the third
          bucket now, so the page lists them once. */}
      {slug && projectQuery.isSuccess && (
        <OverviewBuckets
          slug={slug}
          branchId={branchId}
          signals={signals}
          signalsPending={isSignalsPending}
          signalsError={signalsQuery.isError}
          scanned={!!summary && hasExecutedScanJob(summary)}
        />
      )}

      {/* What the reader owns or watches, with its open signals. */}
      {slug && projectQuery.isSuccess && authUser && (
        <OverviewMine slug={slug} userId={authUser.id} signals={signals} />
      )}

      {/* Plan-branch reviews asked of the reader; absent when there are none. */}
      {slug && projectQuery.isSuccess && authUser && <OverviewWaitingOnYou currentSlug={slug} />}

      {/* Volume — one scan config, named. Once labelled "project total", where it plotted 2.4 % of
          acme-ios's volume directly above a "Top events" row 12× larger. */}
      {!projectUnavailable && (
        <OverviewVolumePanel
          volumeScanName={volumeScanName}
          isVolumePending={isVolumePending}
          projectTotalPath={projectTotalPath}
          volumePointsLength={volumePoints.length}
          volumeCounts={volumeCounts}
          volumeSummary={volumeSummary}
          volumeCadence={volumeCadence}
          chartStyle={chartStyle}
          isError={volumeQuery.isError}
          error={volumeQuery.error}
          onRetry={() => {
            void volumeQuery.refetch()
          }}
        />
      )}

      {/* Top events by volume — summed across EVERY scan config, unlike the
          volume card above it, which charts one. Saying so is what stops the
          two panels reading as a contradiction. */}
      {!projectUnavailable && (
        <OverviewTopEventsPanel
          slug={slug}
          topEvents={topEvents}
          maxTopVolume={maxTopVolume}
          isPending={isTopEventsPending}
          isError={topEventsQuery.isError}
          error={topEventsQuery.error}
          onRetry={() => {
            void topEventsQuery.refetch()
          }}
        />
      )}

      {/* Recent activity — not while the rail shows the same feed beside it. */}
      {!railShowsActivity && !projectUnavailable && (
        <OverviewActivityPanel
          activity={activity}
          isError={activityQuery.isError}
          error={activityQuery.error}
          isLoading={activityQuery.isLoading}
          onRetry={() => {
            void activityQuery.refetch()
          }}
        />
      )}

      {/* Plan health (F15, #268): the main plan's score beside the sources'. */}
      <div className="grid gap-4 lg:grid-cols-2">
        {slug && <OverviewPlanHealthPanel slug={slug} sparklineVariant={chartStyle} />}

        {/* Source health */}
        <OverviewSourceHealthPanel
          slug={slug}
          sourcesCount={sources.length}
          sortedSources={sortedSources}
          freshnessItems={freshnessItems}
          lateScans={lateScans}
          isError={sourcesQuery.isError}
          error={sourcesQuery.error}
          isLoading={sourcesQuery.isLoading}
          onRetry={() => {
            void sourcesQuery.refetch()
          }}
        />
      </div>
      </>
      )}
    </PageContainer>
  )
}
