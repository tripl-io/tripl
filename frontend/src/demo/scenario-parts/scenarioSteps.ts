import { getMetricMonitoringPath } from '@/lib/monitoring'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { SCENARIO_SEEDED } from '../scenarioSeeded'
import {
  CHAPTER_BLURBS,
  CHAPTER_IDS,
  CHAPTER_TITLES,
  FIRST_CHAPTER,
  chapterStatus,
  scenarioMetricArtifact,
  scenarioScanArtifact,
  type ChapterId,
  type ChapterListEntry,
  type ScenarioState,
  type ScenarioStep,
  type ScenarioStepId,
} from './scenarioTypes'

/**
 * A chapter's steps, links resolved against the state collected so far (the
 * live-loop deep links follow the persisted artifacts, exactly as in v1).
 */
export function buildChapterSteps(
  slug: string,
  chapterId: ChapterId,
  state: ScenarioState,
): [ScenarioStep, ...ScenarioStep[]] {
  const base = projectPath(currentOrgSlug(), slug)
  const scans = `${base}/scans`
  switch (chapterId) {
    case 'find-what-broke':
      return [
        {
          id: 'find-what-broke/open-mismatch',
          title: 'Open an incident',
          instruction: "Open the highlighted incident: an hour when the warehouse disagreed with the event's usual volume.",
          cue: 'Click the highlighted incident to open its chart.',
          to: `${base}/anomalies`,
          ctaLabel: 'Open Anomalies',
          coach: { side: 'top', align: 'start', emphasis: 'ring' },
        },
        {
          id: 'find-what-broke/see-slice',
          title: 'See the slice that explains it',
          instruction:
            'Why it changed splits the change by slice. Here one platform carries most of it: that is where to look.',
          cue: 'Click the top value under platform in Why it changed.',
          entry: 'find-what-broke/open-mismatch',
          to: `${base}/anomalies`,
          ctaLabel: 'Open Anomalies',
          coach: { side: 'top', align: 'start', emphasis: 'ring' },
        },
        {
          id: 'find-what-broke/give-verdict',
          title: 'Give a verdict',
          instruction:
            'Say what it was: expected, a tracking bug, or a real change. The verdict stays with the incident and the next alert.',
          cue: 'Pick a verdict in the Signal card and click Save verdict.',
          entry: 'find-what-broke/open-mismatch',
          to: `${base}/anomalies`,
          ctaLabel: 'Open Anomalies',
          coach: { side: 'top', align: 'start', emphasis: 'ring', tag: 'Pick a verdict' },
        },
      ]
    case 'added-to-project': {
      const eventPath = state.chapters['added-to-project']?.artifacts?.eventPath
      return [
        {
          id: 'added-to-project/find-event',
          title: 'Find an event',
          instruction: `Find an event you know by name, say ${SCENARIO_SEEDED.foundEventName}: its page shows when it last arrived, its volume and its owner.`,
          cue: 'Press Ctrl K (⌘K on a Mac), type the name and pick the event.',
          to: `${base}/overview`,
          ctaLabel: 'Open Home',
        },
        {
          id: 'added-to-project/open-signal',
          title: 'Open a signal from a message',
          instruction:
            'Alerts reach you as a message in the team channel. Open one in the Delivery log and follow its link to the chart.',
          cue: 'Expand a delivery and click the link beside its event.',
          to: `${base}/alerting?section=audit`,
          ctaLabel: 'Open Delivery log',
        },
        {
          id: 'added-to-project/watch',
          title: 'Press Watch',
          instruction: `Press Watch on ${SCENARIO_SEEDED.foundEventName}. The channel is for everyone; Watch sends that event's signals and comments to you alone.`,
          cue: 'Click Watch in the event header.',
          to: eventPath ?? `${base}/events`,
          ctaLabel: eventPath ? 'Open the event' : 'Open Events',
        },
      ]
    }
    case 'live-loop': {
      const scan = scenarioScanArtifact(state)
      const metric = scenarioMetricArtifact(state)
      return [
        {
          id: 'live-loop/run-scan',
          title: 'Run a scan',
          instruction: 'Run a scan to pull fresh volume from the demo warehouse.',
          cue: 'Click Run now.',
          to: scans,
          ctaLabel: 'Open Scans',
          // Read only by the scan header (ScanConfigDetailView), where Run now is
          // right-aligned and the header's own causal note runs 620px out to its
          // left. `align: 'end'` opened the card back across that note and cut it
          // mid-word, hiding the one clause that qualifies this very button:
          // metric points are collected on the schedule, "not by Run now".
          // `align: 'start'` grows the card into the header's empty
          // right gutter instead. The scan LIST uses the same step from inside a
          // <td>, where the card docks and this placement is ignored.
          coach: { side: 'bottom', align: 'start', emphasis: 'ring' },
        },
        {
          id: 'live-loop/watch-scan',
          title: 'Watch it land',
          instruction: 'Your scan is running. Watch it complete and see what it changed.',
          cue: 'Nothing to click — the highlighted run turns green in a few seconds.',
          to: scan ? `${scans}/${scan.scanConfigId}` : scans,
          ctaLabel: 'Open the run',
          coach: { side: 'top', align: 'start', emphasis: 'ring', tag: 'Watch' },
        },
        {
          id: 'live-loop/collect-metric',
          title: 'Collect a metric',
          instruction: 'Pick a metric and collect it now — the same worker a real project uses.',
          cue: 'Open the ⋮ menu on a metric and choose Collect now.',
          to: `${base}/metrics`,
          ctaLabel: 'Open Metrics',
          coach: { side: 'left', align: 'center', emphasis: 'ring', tag: 'Open this menu' },
        },
        {
          id: 'live-loop/see-chart',
          title: 'See the chart move',
          instruction: 'Open the metric to see the series your collection just recomputed.',
          cue: 'Click the highlighted metric name.',
          to: metric ? getMetricMonitoringPath(slug, metric.metricId) : `${base}/metrics`,
          ctaLabel: 'Open the chart',
          coach: { side: 'top', align: 'start', emphasis: 'ring' },
        },
      ]
    }
    case 'edit-event': {
      // Once open-editor lands, the recorded editor pathname is the surface the
      // remaining steps' controls live on — deep-link there, not at the list.
      const editorPath = state.chapters['edit-event']?.artifacts?.editorPath
      const editor = editorPath ?? `${base}/events`
      const editorCta = editorPath ? 'Open the editor' : 'Open Events'
      return [
        {
          id: 'edit-event/open-editor',
          title: 'Open an event',
          instruction: `Open ${SCENARIO_SEEDED.editedEventName} in the tracking plan to edit it.`,
          cue: `Click the pencil next to ${SCENARIO_SEEDED.editedEventName}.`,
          to: `${base}/events`,
          ctaLabel: 'Open Events',
          coach: { side: 'right', align: 'center', emphasis: 'ring' },
        },
        {
          id: 'edit-event/set-value',
          title: 'Try a documented value',
          instruction: `Type ${SCENARIO_SEEDED.editedFieldValue} into Product ID — one of the documented values listed under the field. The guide moves on by itself; do not save yet.`,
          cue: `Select the text in Product ID and type ${SCENARIO_SEEDED.editedFieldValue}.`,
          entry: 'edit-event/open-editor',
          to: editor,
          ctaLabel: editorCta,
          coach: { side: 'top', align: 'start', emphasis: 'ring', tag: 'Type here' },
        },
        {
          id: 'edit-event/set-token',
          title: 'Switch to the property',
          instruction: `Now put the property back: a property such as ${SCENARIO_SEEDED.editedFieldToken} stands for every documented value at once.`,
          cue: `Clear Product ID, type $ and pick ${SCENARIO_SEEDED.editedFieldToken}.`,
          entry: 'edit-event/open-editor',
          to: editor,
          ctaLabel: editorCta,
          coach: { side: 'top', align: 'start', emphasis: 'ring', tag: 'Type $ here' },
        },
        {
          id: 'edit-event/save',
          title: 'Save the event',
          instruction: 'Save the event — the tracking plan updates immediately.',
          cue: 'Click Save event.',
          entry: 'edit-event/open-editor',
          to: editor,
          ctaLabel: editorCta,
          coach: { side: 'top', align: 'end', emphasis: 'ring' },
        },
      ]
    }
    case 'variables':
      return [
        {
          id: 'variables/open-variables',
          title: 'Open Properties',
          instruction: 'Open the Properties settings — the templating layer behind field values.',
          cue: 'Click Properties in the sidebar, under More.',
          to: `${base}/variables`,
          ctaLabel: 'Open Properties',
        },
        {
          id: 'variables/inspect-values',
          title: 'Inspect product_id',
          instruction: `Open ${SCENARIO_SEEDED.driftVariableName} to compare observed values against the documented list.`,
          cue: `Click the pencil on the ${SCENARIO_SEEDED.driftVariableName} row.`,
          to: `${base}/variables`,
          ctaLabel: 'Open Properties',
          coach: { side: 'left', align: 'center', emphasis: 'ring' },
        },
        {
          id: 'variables/see-drift',
          title: 'Review the value drift',
          instruction:
            'A scan saw prod_weekly outside the documented values — review the drift row.',
          cue: 'Click Accept on the drift row — it adds prod_weekly to the documented list.',
          entry: 'variables/inspect-values',
          to: `${base}/variables`,
          ctaLabel: 'Open Properties',
          // The ring is on Accept itself (VariableDriftSection), so the
          // default "Click here" names it.
          coach: { side: 'top', align: 'start', emphasis: 'ring' },
        },
      ]
    case 'branches':
      return [
        {
          id: 'branches/open-branches',
          title: 'Open Branches',
          instruction: 'Open plan branches — version control for the tracking plan.',
          cue: 'Click Plan branches in the sidebar, under More.',
          to: `${base}/branches`,
          ctaLabel: 'Open Branches',
        },
        {
          id: 'branches/open-branch',
          title: 'Open the feature branch',
          instruction: `Open ${SCENARIO_SEEDED.branchName} to review its pending change.`,
          cue: `Click ${SCENARIO_SEEDED.branchName} in the branch list.`,
          to: `${base}/branches`,
          ctaLabel: 'Open Branches',
          coach: { side: 'right', align: 'center', emphasis: 'ring' },
        },
        {
          id: 'branches/review-diff',
          title: 'Review the diff',
          instruction: `Expand the change to ${SCENARIO_SEEDED.changedEventName} — one modified event, before and after.`,
          cue: `Click the ${SCENARIO_SEEDED.changedEventName} row under Changes.`,
          entry: 'branches/open-branch',
          to: `${base}/branches`,
          ctaLabel: 'Open Branches',
          coach: { side: 'top', align: 'start', emphasis: 'ring' },
        },
        {
          id: 'branches/comment',
          title: 'Leave a comment',
          instruction: 'Post a review comment (or approve) — merging stays your call.',
          cue: 'Write a line in the comment box and click Comment.',
          entry: 'branches/open-branch',
          to: `${base}/branches`,
          ctaLabel: 'Open Branches',
          coach: { side: 'top', align: 'start', emphasis: 'ring', tag: 'Comment here' },
        },
      ]
    case 'reconcile':
      return [
        {
          id: 'reconcile/open-reconciliation',
          title: 'Open Reconciliation',
          instruction: 'Open Reconciliation — what the warehouse sees vs what the plan says.',
          cue: 'Click Reconciliation in the sidebar.',
          to: `${base}/reconciliation`,
          ctaLabel: 'Open Reconciliation',
        },
        {
          id: 'reconcile/accept-shadow',
          title: 'Accept an undocumented event',
          instruction: `Accept ${SCENARIO_SEEDED.shadowCandidateName} — warehouse traffic with no planned event.`,
          cue: `Click Accept on the ${SCENARIO_SEEDED.shadowCandidateName} row under Undocumented events.`,
          to: `${base}/reconciliation`,
          ctaLabel: 'Open Reconciliation',
          coach: { side: 'bottom', align: 'end', emphasis: 'ring' },
        },
        {
          id: 'reconcile/review-drift',
          title: 'Resolve a schema drift',
          instruction: `Open the schema-drift badge beside the Events heading and accept the GBP currency ${SCENARIO_SEEDED.schemaDriftEventName} now sends.`,
          cue: 'Click the amber schema-drift badge, then Accept under currency.',
          to: `${base}/events`,
          ctaLabel: 'Open Events',
          coach: { side: 'right', align: 'center', emphasis: 'ring' },
        },
      ]
    case 'alerting':
      return [
        {
          id: 'alerting/open-alerting',
          title: 'Open Alerts',
          instruction: 'Open Alerts — destinations, rules and the local demo sink.',
          cue: 'Click Alerts in the sidebar.',
          to: `${base}/alerting`,
          ctaLabel: 'Open Alerts',
        },
        {
          id: 'alerting/create-rule',
          title: 'Create a rule',
          instruction:
            'Add a rule on the local demo sink — deliveries render locally, nothing is sent.',
          cue: 'Click New rule, give it any name and press Create rule.',
          to: `${base}/alerting?section=monitors`,
          ctaLabel: 'Open Rules',
          coach: { side: 'left', align: 'center', emphasis: 'ring' },
        },
        {
          id: 'alerting/simulate',
          title: 'Simulate a firing',
          instruction: `Replay ${SCENARIO_SEEDED.firingRuleName} to preview a delivery over real anomalies.`,
          cue: `Open the ⋯ menu on ${SCENARIO_SEEDED.firingRuleName} and choose Replay.`,
          to: `${base}/alerting?section=monitors`,
          ctaLabel: 'Open Rules',
          coach: { side: 'left', align: 'center', emphasis: 'ring', tag: 'Open this menu' },
        },
      ]
    case 'explore':
      return [
        {
          id: 'explore/visit-coverage',
          title: 'Check coverage',
          instruction: 'Open Coverage — which platforms and event types actually report.',
          cue: 'Click Coverage in the sidebar, under More.',
          to: `${base}/coverage`,
          ctaLabel: 'Open Coverage',
        },
        {
          id: 'explore/visit-anomaly',
          title: 'Drill into the latest incident',
          instruction:
            'Open Anomalies and drill into the newest open incident — the demo warehouse injects one every day.',
          cue: 'Click the highlighted incident to open its chart. Between incidents, open the volume chart instead.',
          to: `${base}/anomalies`,
          ctaLabel: 'Open Anomalies',
          coach: { side: 'top', align: 'start', emphasis: 'ring' },
        },
        {
          id: 'explore/use-search',
          title: 'Search by meaning',
          instruction:
            'Press Ctrl K (or ⌘K) and try "purchase funnel" or "money back" — search matches meaning, not just names.',
          cue: 'Press Ctrl K (⌘K on a Mac), or click Search in the sidebar.',
          to: `${base}/overview`,
          ctaLabel: 'Open Home',
        },
      ]
  }
}

/** Every chapter in order, resolved for the picker (tour / welcome / strip). */
export function buildChapterList(slug: string, state: ScenarioState): ChapterListEntry[] {
  return CHAPTER_IDS.map((chapterId) => ({
    id: chapterId,
    title: CHAPTER_TITLES[chapterId],
    blurb: CHAPTER_BLURBS[chapterId],
    status: chapterStatus(state, chapterId),
    to: buildChapterSteps(slug, chapterId, state)[0].to,
  }))
}

/** The active chapter's current step (first step of the first chapter as a
 *  fallback, so consumers never hold a null step — mirrors v1's activeScenarioStep). */
export function activeScenarioStep(slug: string, state: ScenarioState): ScenarioStep {
  const chapterId = state.activeChapter ?? FIRST_CHAPTER
  const steps = buildChapterSteps(slug, chapterId, state)
  const stepId = state.chapters[chapterId]?.step
  return steps.find((step) => step.id === stepId) ?? steps[0]
}

/**
 * Deep-link and explore steps complete by ARRIVING somewhere, mirroring how
 * see-chart completes on a route visit. One pure predicate so the provider's
 * route watcher and the tests agree on what counts as arrival.
 */
export function stepCompletedByPath(
  slug: string,
  step: ScenarioStepId,
  pathname: string,
): boolean {
  const base = projectPath(currentOrgSlug(), slug)
  switch (step) {
    case 'find-what-broke/open-mismatch':
      // The incident's drilldown, as for the explore chapter's anomaly step.
      return pathname.startsWith(`${base}/monitoring/`)
    case 'added-to-project/find-event':
      // Search opens an event on its drilldown page, where Watch lives.
      return pathname.startsWith(`${base}/monitoring/event/`)
    case 'edit-event/open-editor':
      // /p/:slug/events/:tab/:eventId/edit — the editor for ANY event counts;
      // the coach mark steers towards the seeded one, but the model cannot
      // know event ids, and editing anything still teaches the surface.
      return pathname.startsWith(`${base}/events/`) && pathname.endsWith('/edit')
    case 'variables/open-variables':
      return pathname.startsWith(`${base}/variables`)
    case 'branches/open-branches':
      return pathname.startsWith(`${base}/branches`)
    case 'reconcile/open-reconciliation':
      return pathname.startsWith(`${base}/reconciliation`)
    case 'alerting/open-alerting':
      return pathname.startsWith(`${base}/alerting`)
    case 'explore/visit-coverage':
      return pathname.startsWith(`${base}/coverage`)
    case 'explore/visit-anomaly':
      // The anomalies list links into /monitoring/:scope/:id — the drilldown
      // is the destination that completes the step.
      return pathname.startsWith(`${base}/monitoring/`)
    default:
      return false
  }
}
