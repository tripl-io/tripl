import { useCallback, useEffect, useRef } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { EntityBranchBanner } from '@/components/EntityBranchBanner'
import { MetricDefinitionCard } from '@/components/monitoring/metric-definition-card'
import { PageContainer } from '@/components/primitives/page-container'
import { usePageTitle } from '@/components/shell-chrome-context'
import { SignalsHeldNotice } from '@/components/source-freshness/signals-held-notice'
import { EntityNotFound, PageSkeleton, QueryErrorState, RefreshFailedNotice } from '@/components/states'
import { scrollBehavior } from '@/components/ui/scroll-behavior'
import { useActiveBranchId, useBranchLinkProps } from '@/hooks/useBranch'
import { useLiveTimeRange } from '@/hooks/useLiveTimeRange'
import { resolveDetailScope } from '@/lib/monitoring'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { useCanWriteProject } from '@/lib/permissions'
import { useAdaptiveRefetchInterval } from '@/realtime/streamContext'
import { IncidentSummary } from './alerting/IncidentSummary'
import { MonitoringDetailLowerSections } from './monitoring/detail-parts/MonitoringDetailLowerSections'
import { MonitoringDetailTabs } from './monitoring/detail-parts/MonitoringDetailTabs'
import { useMonitoringDetailData } from './monitoring/detail-parts/useMonitoringDetailData'
import { EventDetailHero, EventDetailSkeleton } from './monitoring/event/EventDetailHero'
import { EventLifecyclePanel } from './monitoring/event/EventLifecyclePanel'
import { MonitoringDetailHeader } from './monitoring/MonitoringDetailHeader'
import { SignalVerdictCard } from './monitoring/SignalVerdictCard'
import { useAnnotateHandoff } from './monitoring/useAnnotateHandoff'
import { useCommentDraftHandoff } from './monitoring/useCommentDraftHandoff'
import {
  breakdownValueSearch,
  useMonitoringDetailSearch,
  type EventSection,
  type MonitoringDetailTab,
} from './monitoring/useMonitoringDetailSearch'
import { useSectionAnchor } from './monitoring/useSectionAnchor'
import { WhyChangedPanel, type AttributionValueHref } from './monitoring/WhyChangedPanel'

/**
 * One page, four scopes: an event, an event type, a scan's project total, and a
 * catalog metric. The page owns the queries that define the entity (the event,
 * the metric definition, the series); every secondary tab lives under
 * `pages/monitoring/` and owns its own query and error state.
 */

export default function MonitoringDetailPage() {
  const { slug, scope: scopeParam, id, eventId } = useParams<{
    slug: string
    scope?: string
    id?: string
    eventId?: string
  }>()
  const navigate = useNavigate()
  const location = useLocation()
  // Edit, collect, delete and annotations are EditorUserDep; a viewer reads the
  // page without them instead of meeting each as a 403.
  const canWrite = useCanWriteProject()
  // The legacy `/events/detail/:eventId` route carries no `:scope`; default to
  // the event scope when an eventId is present so the page never crashes on an
  // undefined scope (it now redirects to the canonical URL, but stay defensive).
  const scope = resolveDetailScope(scopeParam, eventId)
  // One page, THREE surfaces — the same three-way split navigation.ts makes for
  // these exact routes: `/monitoring/event/` is an Events drilldown (Plan),
  // `/monitoring/metric/` a Metrics one, and everything left under
  // `/monitoring/` (event-type, project-total) belongs to Anomalies.
  // The eyebrow names the nav group and the scope, the rule
  // every page follows, instead of a separate back button above the
  // header; the top bar's breadcrumb is the way back.
  const eyebrow = scope === 'metric'
    ? 'Quality · Metric'
    : scope === 'event_type'
      ? 'Plan · Event type'
      : 'Quality · Project total'

  // Tab, range, granularity and filters live in the URL.
  const [search, searchActions] = useMonitoringDetailSearch()
  const { rangeDays } = search
  const chartsRef = useRef<HTMLDivElement>(null)

  const branchId = useActiveBranchId()
  const branchLink = useBranchLinkProps()
  const scopeId = id ?? eventId ?? ''
  // Reused by the header Edit button and the metric-scope Breakdowns empty state.
  const metricEditPath = projectPath(currentOrgSlug(), slug, `/metrics/${scopeId}/edit`)
  // Catalog metrics measure values (ratios, averages), not event volumes, so the
  // primary chart/tab reads "Value" for the metric scope and "Volume" elsewhere.
  const volumeLabel = scope === 'metric' ? 'Value' : 'Volume'

  // Follows the clock: the upper bound used to be pinned at mount, so a chart
  // left open never showed a bucket recorded after you opened it.
  const timeRange = useLiveTimeRange(rangeDays * 24 * 60 * 60 * 1000)
  // Live-metric/monitoring queries fall back to polling only while the stream is
  // unavailable; metric_collection.updated / signals.updated refresh them live.
  const refetchInterval = useAdaptiveRefetchInterval({ activeMs: 60_000 })

  const {
    isEventScope,
    eventQuery,
    eventPropertyIds,
    event,
    historyQuery,
    eventTypesQuery,
    variablesQuery,
    metricDefinitionQuery,
    metricDefinition,
    metricCollect,
    metricUnit,
    metricValueFormatter,
    metricTooltipFormatter,
    metricSeriesLabel,
    rollupMode,
    rollupPending,
    metricsQuery,
    metrics,
    chartError,
    nativeGranularity,
    granularity,
    setGranularity,
    scanConfigId,
    heldScans,
    hasVersionColumn,
    availableTabs,
    selectedTab,
    discussionQuery,
    markVerifiedMutation,
    distributionScope,
    chartData,
    dataEnd,
    annotationsQuery,
    eventType,
    fieldDefMap,
    metaFieldMap,
    partialBuckets,
    entityQueries,
    failedEntityQuery,
    detailReady,
    latestSignal,
    latestSignalIncidentId,
    chartIsLoading,
    lateDataPending,
  } = useMonitoringDetailData({
    slug,
    scope,
    scopeId,
    branchId,
    search,
    searchActions,
    timeRange,
    refetchInterval,
  })

  // The header's section switch: the choice goes to the URL, and the section
  // scrolls into view. A link carrying `?section=` scrolls once the page has
  // painted the section (the event and its cards arrive after first render).
  const { anchor: anchorSection } = useSectionAnchor()
  // The late queries that grow the page above a section after it has landed.
  const lateDataPendingRef = useRef(lateDataPending)
  useEffect(() => { lateDataPendingRef.current = lateDataPending }, [lateDataPending])
  const anchor = useCallback(
    (getTarget: () => HTMLElement | null, options: { smooth?: boolean } = {}) =>
      anchorSection(getTarget, { ...options, isPending: () => lateDataPendingRef.current }),
    [anchorSection],
  )
  const sectionTarget = (section: EventSection) =>
    section === 'monitoring' ? chartsRef.current : document.getElementById(`event-section-${section}`)
  const deepLinkedSection = useRef<EventSection | null>(null)
  const selectSection = (section: EventSection) => {
    // Recorded so the deep-link effect does not scroll a second time.
    deepLinkedSection.current = section
    searchActions.setSection(section)
    anchor(() => sectionTarget(section), { smooth: true })
  }
  // A chart tab is an explicit act on the Monitoring section: the section nav
  // and `?section=` follow it, and the page stays put (the tabs are on screen).
  const selectTab = (tab: MonitoringDetailTab) => {
    if (isEventScope) {
      deepLinkedSection.current = 'monitoring'
      searchActions.setTab(tab, 'monitoring')
    } else {
      searchActions.setTab(tab)
    }
  }
  const jumpToDiscussion = () => {
    document.getElementById('event-discussion')?.scrollIntoView?.({ behavior: scrollBehavior(), block: 'start' })
    // Only a writer has a composer; a viewer just lands on the thread.
    document.getElementById('event-detail-discussion-body')?.focus({ preventScroll: true })
  }

  const sectionReady = scope === 'event' && Boolean(eventQuery.data)
  useEffect(() => {
    if (!sectionReady || search.section === 'overview') return
    if (deepLinkedSection.current === search.section) return
    deepLinkedSection.current = search.section
    // After the paint, so cards that mounted with the event are laid out.
    const section = search.section
    const frame = requestAnimationFrame(() => anchor(() => sectionTarget(section)))
    return () => cancelAnimationFrame(frame)
    // Once per landing on a section; the click path scrolls for itself.
  }, [sectionReady, search.section, anchor])

  const headerTitle = (() => {
    if (scope === 'metric') return metricDefinition?.display_name ?? 'Metric'
    if (scope === 'project_total') return 'Total volume'
    if (scope === 'event_type') return eventType?.display_name ?? 'Event type'
    // The label an analyst wrote leads when there is one; the identity the scan
    // matches on then sits beneath it in mono.
    return event?.title || (event?.name ?? 'Event')
  })()
  // The top bar names the entity once it has loaded, not the generic fallback.
  const titleEntity = scope === 'metric' ? metricDefinition : scope === 'event_type' ? eventType : scope === 'event' ? event : scope
  usePageTitle(titleEntity ? headerTitle : null)
  const headerIdentity = scope === 'event' && event?.title ? (event.source_name || event.name) : null
  const headerDescription = (() => {
    if (scope === 'metric') {
      if (metricDefinition?.description) return metricDefinition.description
      // A placeholder sentence said nothing; the gap is an invitation to fill
      // it in (#246).
      return metricDefinition && canWrite ? (
        <Link
          to={metricEditPath}
          className="text-fg-tertiary underline decoration-fg-tertiary/50 underline-offset-2 hover:decoration-current"
        >
          Add a description…
        </Link>
      ) : undefined
    }
    if (scope === 'project_total') return 'Every event the scan counts, in one series.'
    if (scope === 'event_type') return eventType?.description || 'Aggregated volume for the event type.'
    return event?.description || 'Monitoring detail for the selected event.'
  })()
  // Why the chart is empty, per scope (#246): a draft is never
  // collected (the header's Activate is the action), and a fact or SQL metric
  // is computed on its own schedule rather than by a scan.
  const chartEmptyDescription = (() => {
    if (scope !== 'metric' || !metricDefinition) {
      return 'Run a scan to start collecting volume metrics for this scope.'
    }
    if (metricDefinition.status === 'draft') return "This metric is a draft and isn't collected."
    if (metricDefinition.kind === 'fact' || metricDefinition.kind === 'sql') {
      return 'No values yet — compute now or wait for the next scheduled run.'
    }
    return 'Run a scan to start collecting values for this metric.'
  })()

  const { annotatePrefill, startAnnotation, consumeAnnotatePrefill } = useAnnotateHandoff({
    ready: detailReady,
    showVolumeTab: () => searchActions.setTab('volume'),
  })
  // A tracking-bug verdict's "Open a comment on the event" (#254), from the
  // Signal card below or handed over by the Anomalies row menu.
  const { commentDraft, startDraft } = useCommentDraftHandoff({ ready: detailReady && isEventScope })
  // The Why panel's per-value links (#255): the Breakdowns tab narrowed to the
  // value where this page has one (the event scope; the metric scope carries
  // no attribution). Event-type and project-total pages have no breakdown
  // view, so their values stay plain text.
  const attributionValueHref: AttributionValueHref | undefined = availableTabs.includes('breakdowns')
    ? (column, value) => `${location.pathname}${breakdownValueSearch(location.search, column, value)}`
    : undefined
  const scanSettingsHref = slug && scanConfigId ? projectPath(currentOrgSlug(), slug, `/scans/${scanConfigId}`) : null
  // A missing entity is not a failure to retry: a deleted event or
  // metric, or a stale link, says so and offers the way back to its list.
  const notFound = scope === 'metric'
    ? { title: 'Metric not found', back: { to: projectPath(currentOrgSlug(), slug, '/metrics'), label: 'Back to Metrics' } }
    : scope === 'event'
      ? { title: 'Event not found', back: { to: projectPath(currentOrgSlug(), slug, '/events'), label: 'Back to Events' } }
      : scope === 'event_type'
        ? { title: 'Event type not found', back: { to: projectPath(currentOrgSlug(), slug, '/anomalies'), label: 'Back to Anomalies' } }
        : { title: 'Scan not found', back: { to: projectPath(currentOrgSlug(), slug, '/anomalies'), label: 'Back to Anomalies' } }
  const entityNoun = scope === 'metric'
    ? 'metric'
    : scope === 'event' ? 'event' : scope === 'event_type' ? 'event type' : 'scan total'
  if (failedEntityQuery) {
    return (
      <PageContainer>
        <QueryErrorState
          title={`Could not load this ${entityNoun}`}
          description="The monitoring page could not fetch data from the backend."
          error={failedEntityQuery.error}
          notFound={notFound}
          // Retry exactly what failed: the metric definition was never retried
          // before, and refetching a disabled query ignores `enabled` and fired
          // a request with a null scan id.
          onRetry={() => {
            for (const query of entityQueries) {
              if (query.isError) void query.refetch()
            }
          }}
        />
      </PageContainer>
    )
  }

  // The metric and event-type pages are titled by their definition: until it
  // arrives, the page's shape, not a generic "Metric" / "Event type" header
  // that then swaps its title.
  if (
    (scope === 'metric' && metricDefinitionQuery.isPending)
    || (scope === 'event_type' && eventTypesQuery.isPending)
  ) {
    return (
      <PageContainer>
        <PageSkeleton
          variant="detail"
          label={scope === 'metric' ? 'Loading metric…' : 'Loading event type…'}
        />
      </PageContainer>
    )
  }
  // The list loaded without this id: a deleted type, or a link from another
  // branch. Titled "Event type" over an empty chart, it read as a real page.
  if (scope === 'event_type' && !eventType) {
    return (
      <PageContainer>
        <EntityNotFound title={notFound.title} back={notFound.back} />
      </PageContainer>
    )
  }

  // The event hero, not the generic header, is what an event page settles into;
  // painting the generic one first made the layout jump.
  if (isEventScope && !event) {
    return (
      <PageContainer>
        <EventDetailSkeleton />
      </PageContainer>
    )
  }

  return (
    // The list pages' container: no padding of its own inside the shell's, and
    // no narrower centred column, so the page lines up with the banner and the
    // top bar.
    <PageContainer>
      {/* Above the title, where the edit page has it: under the chart and
          the KPI tiles nobody saw it. */}
      {isEventScope && event && slug && (
        <EntityBranchBanner
          slug={slug}
          rowBranchId={event.branch_id}
          path={projectPath(currentOrgSlug(), slug, `/monitoring/event/${event.id}`)}
          // Not this id on main: it is the branch row's, which main would
          // render again under a mismatch warning. The main twin's
          // page when the server names one, else the events list on main.
          mainPath={
            event.main_event_id
              ? projectPath(currentOrgSlug(), slug, `/monitoring/event/${event.main_event_id}`)
              : projectPath(currentOrgSlug(), slug, '/events')
          }
        />
      )}
      <RefreshFailedNotice
        queries={[...entityQueries, historyQuery]}
        what={`this ${entityNoun}`}
      />

      {isEventScope && event ? (
        <EventDetailHero
          event={event}
          eventType={eventType}
          metrics={metrics}
          metricsFailed={!metrics && !!chartError}
          // Branch-aware: a bare path would drop the branch out of the URL and
          // leave the editor relying on context alone.
          onEdit={canWrite ? () => {
            const link = branchLink(
              projectPath(currentOrgSlug(), slug, `/events/${event.event_type?.name ?? 'all'}/${event.id}/edit`),
              event.branch_id ?? branchId,
            )
            navigate(link.to, { state: link.state })
          } : undefined}
          onOpenCharts={() => {
            selectSection('monitoring')
            searchActions.setTab('volume', 'monitoring')
          }}
          section={search.section}
          onSelectSection={selectSection}
          discussionCount={discussionQuery.data?.length}
          onDiscuss={jumpToDiscussion}
          onMarkVerified={canWrite && !event.reviewed && !markVerifiedMutation.isPending
            ? () => markVerifiedMutation.mutate()
            : undefined}
          slug={slug}
        />
      ) : (
        <MonitoringDetailHeader
          slug={slug}
          scope={scope}
          scopeId={scopeId}
          eyebrow={eyebrow}
          title={headerTitle}
          identity={headerIdentity}
          description={headerDescription}
          eventType={eventType}
          metrics={metrics}
          metricDefinition={metricDefinition}
          metricEditPath={metricEditPath}
          metricCollect={metricCollect}
          canWrite={canWrite}
        />
      )}

      {/* The verdict on the flagged bucket, where it is investigated (#254). */}
      {/* Mounted without a signal too: a draft outlives the signal closing. */}
      {slug && (
        <SignalVerdictCard
          // One card per scope: it re-seeds itself from a newer signal, and
          // keeps an unsaved verdict on the bucket it was written for.
          key={`${scope}|${scopeId}`}
          slug={slug}
          signal={latestSignal}
          canWrite={canWrite}
          onOpenComment={isEventScope ? startDraft : undefined}
          // The hero headline states the move on an event page, but only when
          // its mini chart has data to draw.
          showFact={!isEventScope || !metrics?.data?.length}
        />
      )}

      {/* The summary of the incident this signal was routed into (F14, #267);
          an unrouted signal has none, and nothing renders while AI is off. */}
      {slug && latestSignalIncidentId && (
        <IncidentSummary
          slug={slug}
          correlationGroupId={latestSignalIncidentId}
          canWrite={canWrite}
          defaultOpen
        />
      )}

      {/* Which breakdown values and release the flagged change comes from (#255). */}
      {slug && latestSignal && (
        <WhyChangedPanel
          signal={latestSignal}
          valueHref={attributionValueHref}
          scanSettingsHref={scanSettingsHref}
        />
      )}

      {slug && <SignalsHeldNotice slug={slug} items={heldScans} />}

      {/* Sunset watch findings and successor adoption (#258). */}
      {isEventScope && event && slug && <EventLifecyclePanel slug={slug} event={event} />}

      {/* What this catalog metric computes, visible without opening Edit. */}
      {scope === 'metric' && slug && metricDefinition && (
        <MetricDefinitionCard slug={slug} definition={metricDefinition} />
      )}

      <MonitoringDetailTabs
        chartsRef={chartsRef}
        slug={slug}
        scope={scope}
        scopeId={scopeId}
        volumeLabel={volumeLabel}
        selectedTab={selectedTab}
        onSelectTab={selectTab}
        hasVersionColumn={hasVersionColumn}
        scanConfigId={scanConfigId}
        eventType={eventType}
        metricDefinition={metricDefinition}
        metricUnit={metricUnit}
        metrics={metrics}
        metricsIsPending={metricsQuery.isPending}
        chartData={chartData}
        chartIsLoading={chartIsLoading}
        chartError={chartError}
        onRetryChart={() => void metricsQuery.refetch()}
        chartEmptyDescription={chartEmptyDescription}
        granularity={granularity}
        nativeGranularity={nativeGranularity}
        rollupMode={rollupMode}
        rollupPending={rollupPending}
        rangeDays={rangeDays}
        timeRange={timeRange}
        refetchInterval={refetchInterval}
        partialBuckets={partialBuckets}
        metricSeriesLabel={metricSeriesLabel}
        metricValueFormatter={metricValueFormatter}
        metricTooltipFormatter={metricTooltipFormatter}
        annotationsQuery={annotationsQuery}
        annotatePrefill={annotatePrefill}
        onAnnotatePrefillConsumed={consumeAnnotatePrefill}
        dataEnd={dataEnd}
        canWrite={canWrite}
        onAnnotate={canWrite ? startAnnotation : undefined}
        onGranularityChange={setGranularity}
        search={search}
        searchActions={searchActions}
        metricEditPath={metricEditPath}
        distributionScope={distributionScope}
        latestSignal={latestSignal}
      />

      <MonitoringDetailLowerSections
        slug={slug}
        scope={scope}
        scopeId={scopeId}
        branchId={branchId}
        isEventScope={isEventScope}
        canWrite={canWrite}
        event={event}
        eventType={eventType}
        eventPropertyIds={eventPropertyIds}
        fieldDefMap={fieldDefMap}
        metaFieldMap={metaFieldMap}
        variables={variablesQuery.data}
        history={historyQuery.data}
        historyError={historyQuery.isLoadingError ? historyQuery.error : undefined}
        onRetryHistory={() => void historyQuery.refetch()}
        metricDefinition={metricDefinition}
        commentDraft={commentDraft}
      />
    </PageContainer>
  )
}
