/**
 * The coached demo scenario — pure model, v3: chapters.
 *
 * v1 was a single four-step chain. v2 turns the scenario into
 * an ordered set of CHAPTERS — find-what-broke, added-to-project, edit-event,
 * variables, branches, reconcile, alerting, explore, live-loop — each a short
 * step chain over one product area.
 * One chapter is active at a time; per-chapter progress, dismissal and restart
 * are all first-class, and the strip offers the next chapter when one lands.
 *
 * Completion semantics differ by chapter, deliberately:
 * - live-loop keeps its artifact-bound watches (the runtime tick manufactures
 *   real jobs constantly, so only the artifact the user's own action produced
 *   can advance it — see the v1 rationale below).
 * - every other chapter advances on DIRECT notifications: either a route visit
 *   (deep-link steps, the explore chapter) or a `stepCompleted` fired from the
 *   exact mutation the user performed (save event, post comment, accept drift…).
 *   No polling is added for them.
 *
 * The persisted shape shares the v1 localStorage key. Valid v1/v2 blobs migrate
 * forward; v2 edit-event progress restarts because its deterministic target
 * changed. A stored state nobody touched, saved when live-loop still opened the
 * scenario, reads as today's fresh state. Unknown/malformed versions read fresh. Kept free of React so every
 * transition is unit-testable without rendering.
 */

import {
  CHAPTER_IDS,
  CHAPTER_STEP_IDS,
  chapterStatus,
  encodeScanArtifact,
  freshChapterState,
  scenarioMetricArtifact,
  scenarioScanArtifact,
  stepChapter,
  type ChapterId,
  type ChapterState,
  type ScenarioEvent,
  type ScenarioState,
} from './scenario-parts/scenarioTypes'

export {
  CHAPTER_BLURBS,
  CHAPTER_IDS,
  CHAPTER_STEP_IDS,
  CHAPTER_TITLES,
  FIRST_CHAPTER,
  SCENARIO_HINT_COPY,
  SCENARIO_SEEDED,
  SCENARIO_STEP_IDS,
  chapterStatus,
  initialScenarioState,
  scenarioMetricArtifact,
  scenarioScanArtifact,
  stepChapter,
  type ChapterId,
  type ChapterListEntry,
  type ChapterState,
  type ChapterStatus,
  type ScenarioCoachPlacement,
  type ScenarioEvent,
  type ScenarioHint,
  type ScenarioMetricArtifact,
  type ScenarioScanArtifact,
  type ScenarioState,
  type ScenarioStatus,
  type ScenarioStep,
  type ScenarioStepId,
} from './scenario-parts/scenarioTypes'
export {
  activeScenarioStep,
  buildChapterList,
  buildChapterSteps,
  stepCompletedByPath,
} from './scenario-parts/scenarioSteps'
export {
  readScenarioState,
  scenarioStorageKey,
  writeScenarioState,
} from './scenario-parts/scenarioPersistence'

export function activeChapterState(state: ScenarioState): ChapterState | undefined {
  return state.activeChapter ? state.chapters[state.activeChapter] : undefined
}

/** True while a chapter is running — the strip's "coach me" condition. */
export function isScenarioActive(state: ScenarioState): boolean {
  return activeChapterState(state)?.status === 'active'
}

/** Zero-based position of the active chapter's step, for progress segments. */
export function scenarioStepIndex(state: ScenarioState): number {
  const chapter = state.activeChapter
  const chapterState = activeChapterState(state)
  if (!chapter || !chapterState) return 0
  return Math.max(0, CHAPTER_STEP_IDS[chapter].indexOf(chapterState.step))
}

/**
 * The chapter to offer once one completes: the next in order that has not been
 * completed, wrapping past the end. Null when every chapter is done.
 */
export function nextChapterId(state: ScenarioState): ChapterId | null {
  const from = state.activeChapter ? CHAPTER_IDS.indexOf(state.activeChapter) : -1
  for (let offset = 1; offset <= CHAPTER_IDS.length; offset += 1) {
    const candidate = CHAPTER_IDS[(from + offset) % CHAPTER_IDS.length]
    if (candidate === undefined || candidate === state.activeChapter) continue
    if (chapterStatus(state, candidate) !== 'completed') return candidate
  }
  return null
}

/**
 * True while an artifact the user started is still being watched. The strip
 * pulses on this; it is never true just because the demo's own tick is busy.
 */
export function isScenarioWatching(state: ScenarioState): boolean {
  if (state.activeChapter !== 'live-loop') return false
  const chapter = state.chapters['live-loop']
  if (!chapter || chapter.status !== 'active') return false
  if (chapter.step === 'live-loop/watch-scan') return scenarioScanArtifact(state) !== undefined
  if (chapter.step === 'live-loop/collect-metric') {
    return scenarioMetricArtifact(state) !== undefined
  }
  return false
}

function withChapter(
  state: ScenarioState,
  chapterId: ChapterId,
  chapter: ChapterState,
): ScenarioState {
  return { ...state, chapters: { ...state.chapters, [chapterId]: chapter } }
}

/**
 * Every transition. Immutable: each case returns a new state.
 *
 * Chapter lifecycle events act on any chapter; progress events act only on the
 * ACTIVE chapter while it is running, so a background poll resolving after the
 * user walked away (or switched chapters) cannot drag the strip back. live-loop
 * failures regress to a retryable step with a hint, exactly as in v1.
 */
export function scenarioReducer(state: ScenarioState, event: ScenarioEvent): ScenarioState {
  switch (event.type) {
    case 'startChapter': {
      const existing = state.chapters[event.chapter]
      // Resume an in-flight or dismissed chapter where it left off; a
      // completed (or never-started) one starts from its first step.
      const chapter =
        existing && (existing.status === 'active' || existing.status === 'dismissed')
          ? { ...existing, status: 'active' as const }
          : freshChapterState(event.chapter)
      const chapters = { ...state.chapters, [event.chapter]: chapter }
      // Pause the chapter being switched away from (progress kept), so only
      // one chapter ever holds status 'active' — the picker keys on it.
      const outgoingId = state.activeChapter
      if (outgoingId && outgoingId !== event.chapter) {
        const outgoing = state.chapters[outgoingId]
        if (outgoing?.status === 'active') {
          chapters[outgoingId] = { ...outgoing, status: 'dismissed' }
        }
      }
      return { v: 3, activeChapter: event.chapter, chapters, engaged: true }
    }

    case 'restartChapter':
      return {
        v: 3,
        activeChapter: event.chapter,
        chapters: { ...state.chapters, [event.chapter]: freshChapterState(event.chapter) },
        engaged: true,
      }

    case 'dismissChapter': {
      const existing = state.chapters[event.chapter]
      const activeChapter = state.activeChapter === event.chapter ? null : state.activeChapter
      // A completed chapter stays completed: dismissing its victory strip only
      // clears the pointer, so the picker and nextChapterId keep seeing it done.
      if (!existing || existing.status === 'dismissed' || existing.status === 'completed') {
        return activeChapter === state.activeChapter ? state : { ...state, activeChapter }
      }
      return {
        ...state,
        activeChapter,
        chapters: { ...state.chapters, [event.chapter]: { ...existing, status: 'dismissed' } },
      }
    }

    default:
      break
  }

  const chapterId = state.activeChapter
  if (!chapterId) return state
  const chapter = state.chapters[chapterId]
  if (!chapter || chapter.status !== 'active') return state

  if (event.type === 'stepCompleted') {
    if (stepChapter(event.step) !== chapterId || chapter.step !== event.step) return state
    const steps = CHAPTER_STEP_IDS[chapterId]
    const next = steps[steps.indexOf(event.step) + 1]
    // The editor the user actually opened is where the remaining edit-event
    // controls live — remember it so set-value/save deep-link back inside.
    // added-to-project keeps the event page the visitor found: Watch lives there.
    const artifacts =
      event.step === 'edit-event/open-editor' && event.path
        ? { ...chapter.artifacts, editorPath: event.path }
        : event.step === 'added-to-project/find-event' && event.path
          ? { ...chapter.artifacts, eventPath: event.path }
          : chapter.artifacts
    const updated: ChapterState = next
      ? { ...chapter, step: next, artifacts, hint: undefined }
      : { ...chapter, status: 'completed', artifacts, hint: undefined }
    return withChapter(state, chapterId, updated)
  }

  if (event.type === 'skipStep') {
    if (stepChapter(event.step) !== chapterId || chapter.step !== event.step) return state
    const steps = CHAPTER_STEP_IDS[chapterId]
    const next = steps[steps.indexOf(event.step) + 1]
    let artifacts = chapter.artifacts
    if (chapterId === 'live-loop' && artifacts) {
      const cleaned = { ...artifacts }
      delete cleaned.scanConfigId
      delete cleaned.scanJobId
      delete cleaned.scanStartedAt
      delete cleaned.metricId
      delete cleaned.metricStartedAt
      artifacts = Object.keys(cleaned).length > 0 ? cleaned : undefined
    }
    const updated: ChapterState = next
      ? { ...chapter, step: next, artifacts, hint: undefined }
      : { ...chapter, status: 'completed', artifacts, hint: undefined }
    return withChapter(state, chapterId, updated)
  }

  // Everything below is live-loop's artifact machinery.
  if (chapterId !== 'live-loop') return state

  switch (event.type) {
    case 'scanRunStarted':
      // A second run before the first lands replaces the artifact: the user is
      // watching the run they just fired, not the one they abandoned.
      return withChapter(state, 'live-loop', {
        status: 'active',
        step: 'live-loop/watch-scan',
        artifacts: encodeScanArtifact({
          scanConfigId: event.scanConfigId,
          scanJobId: event.scanJobId,
          startedAt: event.at,
        }),
      })

    case 'scanSettled': {
      if (chapter.step !== 'live-loop/watch-scan' || !scenarioScanArtifact(state)) return state
      if (event.outcome === 'completed') {
        // The scan artifact survives the step: it is the record of what landed,
        // and the strip links back to it while the user collects a metric.
        return withChapter(state, 'live-loop', {
          status: 'active',
          step: 'live-loop/collect-metric',
          artifacts: chapter.artifacts,
        })
      }
      return withChapter(state, 'live-loop', {
        status: 'active',
        step: 'live-loop/run-scan',
        hint: event.outcome === 'stale' ? 'scan-stale' : 'scan-failed',
      })
    }

    case 'collectStarted': {
      if (chapter.step !== 'live-loop/collect-metric') return state
      return withChapter(state, 'live-loop', {
        ...chapter,
        artifacts: {
          ...chapter.artifacts,
          metricId: event.metricId,
          metricStartedAt: String(event.at),
        },
        hint: undefined,
      })
    }

    case 'collectSettled': {
      if (chapter.step !== 'live-loop/collect-metric' || !scenarioMetricArtifact(state)) {
        return state
      }
      if (event.outcome === 'success') {
        return withChapter(state, 'live-loop', {
          status: 'active',
          step: 'live-loop/see-chart',
          artifacts: chapter.artifacts,
        })
      }
      const scan = scenarioScanArtifact(state)
      return withChapter(state, 'live-loop', {
        status: 'active',
        step: 'live-loop/collect-metric',
        ...(scan ? { artifacts: encodeScanArtifact(scan) } : {}),
        hint: 'collect-failed',
      })
    }

    case 'chartVisited': {
      // Only the chart of the metric they actually collected finishes the
      // chapter; wandering onto some other metric's chart is not the payoff.
      if (chapter.step !== 'live-loop/see-chart') return state
      if (scenarioMetricArtifact(state)?.metricId !== event.metricId) return state
      return withChapter(state, 'live-loop', { ...chapter, status: 'completed', hint: undefined })
    }

    case 'watchTimedOut': {
      // The run may well still be going — we simply stop claiming to be
      // watching it, and hand the user back the action they can repeat.
      if (chapter.step === 'live-loop/watch-scan' && scenarioScanArtifact(state)) {
        return withChapter(state, 'live-loop', {
          status: 'active',
          step: 'live-loop/run-scan',
          hint: 'watch-timeout',
        })
      }
      if (chapter.step === 'live-loop/collect-metric' && scenarioMetricArtifact(state)) {
        const scan = scenarioScanArtifact(state)
        return withChapter(state, 'live-loop', {
          status: 'active',
          step: 'live-loop/collect-metric',
          ...(scan ? { artifacts: encodeScanArtifact(scan) } : {}),
          hint: 'watch-timeout',
        })
      }
      return state
    }
  }

  return state
}
