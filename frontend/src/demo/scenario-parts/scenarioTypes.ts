import { SCENARIO_SEEDED } from '../scenarioSeeded'

export { SCENARIO_SEEDED }

export type ChapterId =
  | 'find-what-broke'
  | 'added-to-project'
  | 'live-loop'
  | 'edit-event'
  | 'variables'
  | 'branches'
  | 'reconcile'
  | 'alerting'
  | 'explore'

/**
 * The order the picker lists chapters in and the strip offers them. The first
 * chapter is the product's point (an incident, the slice behind it, a verdict);
 * live-loop, the machinery that produces those incidents, comes last.
 */
export const CHAPTER_IDS: readonly ChapterId[] = [
  'find-what-broke',
  'added-to-project',
  'edit-event',
  'variables',
  'branches',
  'reconcile',
  'alerting',
  'explore',
  'live-loop',
]

/** The chapter a fresh scenario opens on. */
export const FIRST_CHAPTER: ChapterId = 'find-what-broke'

export type ChapterStatus = 'not_started' | 'active' | 'completed' | 'dismissed'

/** Step ids are chapter-scoped ('chapter/step') so one flat set covers the app. */
export type ScenarioStepId =
  | 'find-what-broke/open-mismatch'
  | 'find-what-broke/see-slice'
  | 'find-what-broke/give-verdict'
  | 'added-to-project/find-event'
  | 'added-to-project/open-signal'
  | 'added-to-project/watch'
  | 'live-loop/run-scan'
  | 'live-loop/watch-scan'
  | 'live-loop/collect-metric'
  | 'live-loop/see-chart'
  | 'edit-event/open-editor'
  | 'edit-event/set-value'
  | 'edit-event/set-token'
  | 'edit-event/save'
  | 'variables/open-variables'
  | 'variables/inspect-values'
  | 'variables/see-drift'
  | 'branches/open-branches'
  | 'branches/open-branch'
  | 'branches/review-diff'
  | 'branches/comment'
  | 'reconcile/open-reconciliation'
  | 'reconcile/accept-shadow'
  | 'reconcile/review-drift'
  | 'alerting/open-alerting'
  | 'alerting/create-rule'
  | 'alerting/simulate'
  | 'explore/visit-coverage'
  | 'explore/visit-anomaly'
  | 'explore/use-search'

export const CHAPTER_STEP_IDS: Record<ChapterId, readonly [ScenarioStepId, ...ScenarioStepId[]]> = {
  'find-what-broke': [
    'find-what-broke/open-mismatch',
    'find-what-broke/see-slice',
    'find-what-broke/give-verdict',
  ],
  'added-to-project': [
    'added-to-project/find-event',
    'added-to-project/open-signal',
    'added-to-project/watch',
  ],
  'live-loop': [
    'live-loop/run-scan',
    'live-loop/watch-scan',
    'live-loop/collect-metric',
    'live-loop/see-chart',
  ],
  'edit-event': [
    'edit-event/open-editor',
    'edit-event/set-value',
    'edit-event/set-token',
    'edit-event/save',
  ],
  variables: ['variables/open-variables', 'variables/inspect-values', 'variables/see-drift'],
  branches: [
    'branches/open-branches',
    'branches/open-branch',
    'branches/review-diff',
    'branches/comment',
  ],
  reconcile: ['reconcile/open-reconciliation', 'reconcile/accept-shadow', 'reconcile/review-drift'],
  alerting: ['alerting/open-alerting', 'alerting/create-rule', 'alerting/simulate'],
  explore: ['explore/visit-coverage', 'explore/visit-anomaly', 'explore/use-search'],
}

const ALL_STEP_IDS: readonly ScenarioStepId[] = CHAPTER_IDS.flatMap(
  (chapter) => CHAPTER_STEP_IDS[chapter],
)

/** The chapter a step id belongs to. Step ids are 'chapter/step' by contract. */
export function stepChapter(step: ScenarioStepId): ChapterId {
  return step.slice(0, step.indexOf('/')) as ChapterId
}

export type ScenarioStatus = ChapterStatus

/** Why a chapter went backwards. Surfaced as copy, never as a silent reset. */
export type ScenarioHint = 'scan-failed' | 'scan-stale' | 'collect-failed' | 'watch-timeout'

export const CHAPTER_STATUSES: readonly ChapterStatus[] = [
  'not_started',
  'active',
  'completed',
  'dismissed',
]

export const SCENARIO_HINTS: readonly ScenarioHint[] = [
  'scan-failed',
  'scan-stale',
  'collect-failed',
  'watch-timeout',
]

/** Human copy for each regression, so the strip never leaves the user guessing. */
export const SCENARIO_HINT_COPY: Record<ScenarioHint, string> = {
  'scan-failed': 'That run failed. Run the scan again to carry on.',
  'scan-stale': 'That run is gone — the demo was reset. Start with a fresh scan.',
  'collect-failed': 'That collection failed. Try collecting the metric again.',
  'watch-timeout': 'That run is taking longer than usual. Check on it, or start it again.',
}

/** The ScanJob the user's own "Run" produced — the only job live-loop trusts. */
export interface ScenarioScanArtifact {
  scanConfigId: string
  scanJobId: string
  startedAt: number
}

/** The metric the user chose to collect, and when they fired it. */
export interface ScenarioMetricArtifact {
  metricId: string
  startedAt: number
}

/**
 * Per-chapter progress. `step` is the step the user is on while active, and the
 * last step reached otherwise. Artifacts are a flat string record so the shape
 * stays chapter-agnostic; live-loop's typed artifacts are encoded into it via
 * the helpers below.
 */
export interface ChapterState {
  status: ChapterStatus
  step: ScenarioStepId
  artifacts?: Record<string, string>
  hint?: ScenarioHint
}

/**
 * The persisted shape. `v` is checked on read: v1/v2 migrate forward; any other
 * unknown version reads fresh.
 */
export interface ScenarioState {
  v: 3
  activeChapter: ChapterId | null
  chapters: Partial<Record<ChapterId, ChapterState>>
  /**
   * Set once the user starts or restarts a chapter themselves. The initial
   * state is already on live-loop's first step, so the step alone cannot tell
   * a pristine scenario from one the user chose (the strip rule).
   */
  engaged?: true
}

export type ScenarioEvent =
  | { type: 'startChapter'; chapter: ChapterId }
  | { type: 'restartChapter'; chapter: ChapterId }
  | { type: 'dismissChapter'; chapter: ChapterId }
  /** A notify-driven or visit-driven step landed. Ignored unless it is the
   *  active chapter's CURRENT step, so stray notifies can never skip ahead.
   *  `path` is the pathname that completed a visit-driven step, when one did —
   *  edit-event remembers it so later steps can deep-link back into the editor. */
  | { type: 'stepCompleted'; step: ScenarioStepId; path?: string }
  /** Skip the active chapter's current step when its control cannot be used
   *  (already handled, filtered out, or read-only viewer). Ignored unless it
   *  matches the active chapter's CURRENT step. */
  | { type: 'skipStep'; step: ScenarioStepId }
  | { type: 'scanRunStarted'; scanConfigId: string; scanJobId: string; at: number }
  | { type: 'scanSettled'; outcome: 'completed' | 'failed' | 'cancelled' | 'stale' }
  | { type: 'collectStarted'; metricId: string; at: number }
  | { type: 'collectSettled'; outcome: 'success' | 'error' }
  | { type: 'chartVisited'; metricId: string }
  | { type: 'watchTimedOut' }

export function freshChapterState(chapter: ChapterId): ChapterState {
  return { status: 'active', step: CHAPTER_STEP_IDS[chapter][0] }
}

/** A fresh scenario opens on the first chapter, exactly as v1 opened active. */
export function initialScenarioState(): ScenarioState {
  return {
    v: 3,
    activeChapter: FIRST_CHAPTER,
    chapters: { [FIRST_CHAPTER]: freshChapterState(FIRST_CHAPTER) },
  }
}

export function chapterStatus(state: ScenarioState, chapter: ChapterId): ChapterStatus {
  return state.chapters[chapter]?.status ?? 'not_started'
}

/** live-loop's typed scan artifact, decoded from the flat artifact record. */
export function scenarioScanArtifact(state: ScenarioState): ScenarioScanArtifact | undefined {
  const artifacts = state.chapters['live-loop']?.artifacts
  if (!artifacts) return undefined
  const { scanConfigId, scanJobId, scanStartedAt } = artifacts
  if (!scanConfigId || !scanJobId || !scanStartedAt) return undefined
  const startedAt = Number(scanStartedAt)
  if (!Number.isFinite(startedAt)) return undefined
  return { scanConfigId, scanJobId, startedAt }
}

/** live-loop's typed metric artifact, decoded from the flat artifact record. */
export function scenarioMetricArtifact(state: ScenarioState): ScenarioMetricArtifact | undefined {
  const artifacts = state.chapters['live-loop']?.artifacts
  if (!artifacts) return undefined
  const { metricId, metricStartedAt } = artifacts
  if (!metricId || !metricStartedAt) return undefined
  const startedAt = Number(metricStartedAt)
  if (!Number.isFinite(startedAt)) return undefined
  return { metricId, startedAt }
}

export function encodeScanArtifact(artifact: ScenarioScanArtifact): Record<string, string> {
  return {
    scanConfigId: artifact.scanConfigId,
    scanJobId: artifact.scanJobId,
    scanStartedAt: String(artifact.startedAt),
  }
}

/**
 * How a step's coach mark sits on its anchor. Owned by the model so every
 * surface that anchors the same step agrees on placement, and pages stop
 * hardcoding side/align at each call site.
 */
export interface ScenarioCoachPlacement {
  /** The side of the anchor the beacon's tag sits on. */
  side: 'top' | 'right' | 'bottom' | 'left'
  align: 'start' | 'center' | 'end'
  /** 'ring' draws the pulsing beacon around the anchor; 'none' keeps only the guide. */
  emphasis: 'ring' | 'none'
  /** The beacon's tag, on the control itself: what to do there. "Click here" when absent. */
  tag?: string
}

export interface ScenarioStep {
  id: ScenarioStepId
  title: string
  /** What to do next, in one line. Shown in the strip and in the demo guide. */
  instruction: string
  /**
   * The exact gesture, naming the control the way the page labels it ("Click
   * Run now"). The guide prints it under the instruction, beside the ring:
   * visitors read an instruction and still could not tell which control it
   * meant — a ⋮ menu, a pencil — so the guide names it.
   */
  cue?: string
  /**
   * The step whose control leads back to this step's surface. Shown, with
   * this step's guide, whenever this step's own control is not on screen: the
   * drift row lives in a dialog the pencil opens, and a reload or a closed
   * dialog left the visitor told only that the control "isn't visible".
   */
  entry?: ScenarioStepId
  /** Where the action lives. Deep links follow the persisted artifacts. */
  to: string
  ctaLabel: string
  /** Absent on deep-link / visit steps that have no on-surface anchor at all. */
  coach?: ScenarioCoachPlacement
}

export const CHAPTER_TITLES: Record<ChapterId, string> = {
  'find-what-broke': 'Find what broke',
  'added-to-project': 'You were added to a project',
  'live-loop': 'How it works inside',
  'edit-event': 'Edit an event',
  variables: 'Properties & value drift',
  branches: 'Review a branch',
  reconcile: 'Reconcile the plan',
  alerting: 'Route an alert',
  explore: 'Explore the rest',
}

export const CHAPTER_BLURBS: Record<ChapterId, string> = {
  'find-what-broke': 'Open an incident, see the slice that explains it, give a verdict.',
  'added-to-project':
    'Someone else set the project up: find an event, open a signal from a message, press Watch.',
  'live-loop':
    'The machinery behind an incident: run a scan, watch it land, collect a metric, see the chart move.',
  'edit-event': 'Open a planned event, set a documented field value, save it.',
  variables: 'Compare observed values against the documented list and review a drift.',
  branches: 'Open the seeded feature branch, read its diff, leave a comment.',
  reconcile: 'Accept an undocumented event and resolve a schema drift.',
  alerting: 'Create a rule on the local demo sink and simulate a firing.',
  explore: 'Coverage, the anomaly drilldown, and search — the rest of the map.',
}

/** One row of the chapter picker: status plus the first step's deep link. */
export interface ChapterListEntry {
  id: ChapterId
  title: string
  blurb: string
  status: ChapterStatus
  to: string
}

/** Every step id, exported for exhaustive checks in tests. */
export const SCENARIO_STEP_IDS: readonly ScenarioStepId[] = ALL_STEP_IDS
