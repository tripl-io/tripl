import { SCENARIO_STORAGE_PREFIX } from '../demoLocalState'
import { orgStorageKey } from '@/lib/activeOrg'
import {
  CHAPTER_IDS,
  CHAPTER_STATUSES,
  CHAPTER_STEP_IDS,
  SCENARIO_HINTS,
  encodeScanArtifact,
  freshChapterState,
  initialScenarioState,
  type ChapterId,
  type ChapterState,
  type ChapterStatus,
  type ScenarioHint,
  type ScenarioMetricArtifact,
  type ScenarioScanArtifact,
  type ScenarioState,
  type ScenarioStepId,
} from './scenarioTypes'

const STORAGE_PREFIX = SCENARIO_STORAGE_PREFIX

/** The localStorage key a slug's progress lives under — for cross-tab sync. */
export function scenarioStorageKey(slug: string): string {
  return orgStorageKey(`${STORAGE_PREFIX}${slug}`)
}

function isScanArtifact(value: unknown): value is ScenarioScanArtifact {
  if (typeof value !== 'object' || value === null) return false
  const artifact = value as Record<string, unknown>
  return (
    typeof artifact.scanConfigId === 'string' &&
    typeof artifact.scanJobId === 'string' &&
    typeof artifact.startedAt === 'number'
  )
}

function isMetricArtifact(value: unknown): value is ScenarioMetricArtifact {
  if (typeof value !== 'object' || value === null) return false
  const artifact = value as Record<string, unknown>
  return typeof artifact.metricId === 'string' && typeof artifact.startedAt === 'number'
}

const V1_STEP_TO_V2: Record<string, ScenarioStepId> = {
  'run-scan': 'live-loop/run-scan',
  'watch-scan': 'live-loop/watch-scan',
  'collect-metric': 'live-loop/collect-metric',
  'see-chart': 'live-loop/see-chart',
}

/** A valid v1 blob becomes chapters['live-loop']; anything half-trusted reads
 *  fresh — a step whose artifact failed validation could never complete. */
function migrateV1(candidate: Record<string, unknown>): ScenarioState | null {
  const status = candidate.status
  if (status !== 'active' && status !== 'completed' && status !== 'dismissed') return null
  const step = V1_STEP_TO_V2[candidate.step as string]
  if (!step) return null
  if (candidate.scan !== undefined && !isScanArtifact(candidate.scan)) return null
  if (candidate.metric !== undefined && !isMetricArtifact(candidate.metric)) return null
  if (candidate.hint !== undefined && !SCENARIO_HINTS.includes(candidate.hint as ScenarioHint)) {
    return null
  }

  const artifacts: Record<string, string> = {}
  if (candidate.scan) {
    Object.assign(artifacts, encodeScanArtifact(candidate.scan as ScenarioScanArtifact))
  }
  if (candidate.metric) {
    const metric = candidate.metric as ScenarioMetricArtifact
    artifacts.metricId = metric.metricId
    artifacts.metricStartedAt = String(metric.startedAt)
  }

  return {
    v: 3,
    // A dismissed v1 run stays put away; anything else keeps coaching.
    activeChapter: status === 'dismissed' ? null : 'live-loop',
    chapters: {
      'live-loop': {
        status,
        step,
        ...(Object.keys(artifacts).length > 0 ? { artifacts } : {}),
        ...(candidate.hint ? { hint: candidate.hint as ScenarioHint } : {}),
      },
    },
  }
}

function isChapterState(chapterId: ChapterId, value: unknown): value is ChapterState {
  if (typeof value !== 'object' || value === null) return false
  const candidate = value as Record<string, unknown>
  if (!CHAPTER_STATUSES.includes(candidate.status as ChapterStatus)) return false
  if (!CHAPTER_STEP_IDS[chapterId].includes(candidate.step as ScenarioStepId)) return false
  if (candidate.artifacts !== undefined) {
    if (typeof candidate.artifacts !== 'object' || candidate.artifacts === null) return false
    if (Object.values(candidate.artifacts).some((entry) => typeof entry !== 'string')) {
      return false
    }
  }
  if (candidate.hint !== undefined && !SCENARIO_HINTS.includes(candidate.hint as ScenarioHint)) {
    return false
  }
  return true
}

/**
 * Anything we cannot fully vouch for reads as a fresh scenario. A half-trusted
 * state is worse than none: a step whose artifact failed validation can never
 * complete, so the user would be coached towards a dead end.
 */
function parseStoredChapters(
  candidate: Record<string, unknown>,
): Omit<ScenarioState, 'v'> | null {
  const activeChapter = candidate.activeChapter
  if (activeChapter !== null && !CHAPTER_IDS.includes(activeChapter as ChapterId)) return null
  if (typeof candidate.chapters !== 'object' || candidate.chapters === null) return null

  const chapters: Partial<Record<ChapterId, ChapterState>> = {}
  for (const [key, value] of Object.entries(candidate.chapters)) {
    if (!CHAPTER_IDS.includes(key as ChapterId)) return null
    if (!isChapterState(key as ChapterId, value)) return null
    chapters[key as ChapterId] = value
  }
  // An active pointer at a chapter with no state would coach towards nothing.
  if (activeChapter !== null && !chapters[activeChapter as ChapterId]) return null

  return { activeChapter: activeChapter as ChapterId | null, chapters }
}

function migrateV2(candidate: Record<string, unknown>): ScenarioState | null {
  const stored = parseStoredChapters(candidate)
  if (!stored) return null

  const legacyEdit = stored.chapters['edit-event']
  if (!legacyEdit) return { v: 3, ...stored }

  const chapters = { ...stored.chapters }
  if (stored.activeChapter === 'edit-event' && legacyEdit.status === 'active') {
    chapters['edit-event'] = freshChapterState('edit-event')
    return { v: 3, activeChapter: 'edit-event', chapters }
  } else {
    delete chapters['edit-event']
  }
  const activeChapter = stored.activeChapter === 'edit-event' ? null : stored.activeChapter
  return { v: 3, activeChapter, chapters }
}

/**
 * Before "Find what broke" led the order, every fresh scenario was saved
 * sitting on live-loop's first step. A visitor who never touched it still has
 * that state stored: it reads as the new fresh state, so they too open on the
 * first chapter. Anything they did themselves (engaged, other chapters,
 * live-loop progress or a hint) is kept exactly as stored.
 */
function withoutUntouchedLiveLoop(state: ScenarioState): ScenarioState {
  if (state.engaged || state.activeChapter !== 'live-loop') return state
  const ids = Object.keys(state.chapters)
  const liveLoop = state.chapters['live-loop']
  const untouched =
    ids.length === 1 &&
    liveLoop?.status === 'active' &&
    liveLoop.step === CHAPTER_STEP_IDS['live-loop'][0] &&
    liveLoop.artifacts === undefined &&
    liveLoop.hint === undefined
  return untouched ? initialScenarioState() : state
}

function parseScenarioState(raw: string): ScenarioState | null {
  const parsed: unknown = JSON.parse(raw)
  if (typeof parsed !== 'object' || parsed === null) return null
  const candidate = parsed as Record<string, unknown>

  const state =
    candidate.v === 1
      ? migrateV1(candidate)
      : candidate.v === 2
        ? migrateV2(candidate)
        : candidate.v === 3
          ? parseV3(candidate)
          : null
  return state ? withoutUntouchedLiveLoop(state) : null
}

function parseV3(candidate: Record<string, unknown>): ScenarioState | null {
  const stored = parseStoredChapters(candidate)
  if (!stored) return null
  return candidate.engaged === true ? { v: 3, ...stored, engaged: true } : { v: 3, ...stored }
}

export function readScenarioState(slug: string): ScenarioState {
  if (typeof window === 'undefined') return initialScenarioState()
  try {
    const raw = window.localStorage.getItem(scenarioStorageKey(slug))
    if (raw === null) return initialScenarioState()
    return parseScenarioState(raw) ?? initialScenarioState()
  } catch {
    return initialScenarioState()
  }
}

export function writeScenarioState(slug: string, state: ScenarioState): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(scenarioStorageKey(slug), JSON.stringify(state))
  } catch {
    /* ignore — a scenario that cannot remember its place still coaches this session */
  }
}
