// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import {
  CHAPTER_BLURBS,
  CHAPTER_IDS,
  CHAPTER_STEP_IDS,
  SCENARIO_SEEDED,
  SCENARIO_STEP_IDS,
  activeScenarioStep,
  buildChapterList,
  buildChapterSteps,
  chapterStatus,
  initialScenarioState,
  isScenarioActive,
  isScenarioWatching,
  nextChapterId,
  readScenarioState,
  scenarioMetricArtifact,
  scenarioReducer,
  scenarioScanArtifact,
  scenarioStepIndex,
  stepChapter,
  stepCompletedByPath,
  writeScenarioState,
  type ScenarioState,
} from './scenarioModel'
import { at } from '@/test/at'
import { buildNavGroups } from '@/lib/navigation'

const SLUG = 'acme'
const KEY = `tripl-demo-scenario:${SLUG}`

/** live-loop open on its first step, as a returning visitor stored it. */
function liveLoopStart(): ScenarioState {
  return {
    v: 3,
    activeChapter: 'live-loop',
    chapters: { 'live-loop': { status: 'active', step: 'live-loop/run-scan' } },
  }
}

/** State as it looks the moment the user's run is accepted. */
function watching(): ScenarioState {
  return scenarioReducer(liveLoopStart(), {
    type: 'scanRunStarted',
    scanConfigId: 'sc-1',
    scanJobId: 'job-1',
    at: 1000,
  })
}

/** State after the run landed and a collect is in flight. */
function collecting(): ScenarioState {
  const landed = scenarioReducer(watching(), { type: 'scanSettled', outcome: 'completed' })
  return scenarioReducer(landed, { type: 'collectStarted', metricId: 'm-1', at: 2000 })
}

function liveLoop(state: ScenarioState) {
  return state.chapters['live-loop']
}

afterEach(() => {
  window.localStorage.clear()
})

describe('the chapter/step id contract', () => {
  it('scopes every step id to its chapter', () => {
    for (const chapter of CHAPTER_IDS) {
      for (const step of CHAPTER_STEP_IDS[chapter]) {
        expect(step.startsWith(`${chapter}/`)).toBe(true)
        expect(stepChapter(step)).toBe(chapter)
      }
    }
  })

  it('exports one flat step list covering every chapter', () => {
    expect(SCENARIO_STEP_IDS).toHaveLength(
      CHAPTER_IDS.reduce((total, chapter) => total + CHAPTER_STEP_IDS[chapter].length, 0),
    )
  })
})

describe('scenario chapter browser contracts', () => {
  const ALL_STEPS = CHAPTER_IDS.flatMap(chapter =>
    buildChapterSteps(SLUG, chapter, initialScenarioState()),
  )

  it('names the exact gesture for every step', () => {
    // Visitors read an instruction and still could not tell which control it
    // meant — a ⋮ menu, a pencil — so the guide names it.
    for (const step of ALL_STEPS) expect(step.cue, step.id).toBeTruthy()
  })

  it('says "under More" for a sidebar page exactly when the sidebar folds it there', () => {
    // A cue that sends a visitor into More for a main page (or leaves More out
    // for a folded one) points at a row that is not where it says.
    const folded = new Map(
      buildNavGroups(SLUG, undefined).flatMap(group =>
        group.items.map(item => [item.label, group.more === true] as const),
      ),
    )
    let checked = 0
    for (const step of ALL_STEPS) {
      const match = /^Click (.+) in the sidebar/.exec(step.cue ?? '')
      if (!match) continue
      const label = match[1]!
      expect(folded.has(label), `${step.id}: ${label}`).toBe(true)
      expect(step.cue!.includes('under More'), step.id).toBe(folded.get(label))
      checked += 1
    }
    expect(checked).toBeGreaterThan(0)
    const reconcile = ALL_STEPS.find(step => step.id === 'reconcile/open-reconciliation')
    expect(reconcile?.cue).toBe('Click Reconciliation in the sidebar.')
  })

  it('keeps every beacon tag short enough to sit beside its control', () => {
    for (const step of ALL_STEPS) {
      if (step.coach?.tag !== undefined) {
        expect(step.coach.tag.length, step.id).toBeLessThanOrEqual(16)
      }
    }
  })

  it('leads back to a surface only through an earlier coached step of the same chapter', () => {
    for (const chapter of CHAPTER_IDS) {
      const steps = buildChapterSteps(SLUG, chapter, initialScenarioState())
      steps.forEach((step, index) => {
        if (!step.entry) return
        const entryIndex = steps.findIndex(candidate => candidate.id === step.entry)
        expect(entryIndex, step.id).toBeGreaterThanOrEqual(0)
        expect(entryIndex, step.id).toBeLessThan(index)
        expect(steps[entryIndex]?.coach, step.id).toBeDefined()
      })
    }
  })

  it('brings the drift row back through the pencil that opens its dialog', () => {
    const seeDrift = buildChapterSteps(SLUG, 'variables', initialScenarioState()).find(
      step => step.id === 'variables/see-drift',
    )

    expect(seeDrift?.entry).toBe('variables/inspect-values')
  })

  it('edits the seeded product field to a documented value; the anomaly step names no seeded event', () => {
    const editSteps = buildChapterSteps(SLUG, 'edit-event', initialScenarioState())
    const exploreSteps = buildChapterSteps(SLUG, 'explore', initialScenarioState())

    expect(SCENARIO_SEEDED.editedEventName).toBe('Trial Started')
    expect(SCENARIO_SEEDED.editedFieldName).toBe('product_id')
    expect(SCENARIO_SEEDED.editedFieldValue).toBe('prod_monthly')
    expect(SCENARIO_SEEDED.editedFieldToken).toBe('${product_id}')
    expect(editSteps[0].instruction).toContain('Trial Started')
    expect(editSteps[1]).toMatchObject({
      title: 'Try a documented value',
      instruction:
        'Type prod_monthly into Product ID — one of the documented values listed under the field. The guide moves on by itself; do not save yet.',
    })
    expect(editSteps[2]).toMatchObject({
      title: 'Switch to the property',
      instruction:
        'Now put the property back: a property such as ${product_id} stands for every documented value at once.',
    })
    // Incidents come from the demo warehouse's daily calendar, so the step
    // points at whichever opened last rather than at a seeded event.
    expect(at(exploreSteps, 1)).toMatchObject({
      id: 'explore/visit-anomaly',
      title: 'Drill into the latest incident',
    })
    expect(at(exploreSteps, 1).instruction).toContain('newest open incident')
    expect(at(exploreSteps, 1).instruction).not.toContain('Home Screen View')
  })
})

describe('scenarioReducer — live-loop, the happy chain', () => {
  it('runs scan -> watch -> collect -> chart -> completed', () => {
    const run = watching()
    expect(liveLoop(run)?.step).toBe('live-loop/watch-scan')
    expect(scenarioScanArtifact(run)).toEqual({
      scanConfigId: 'sc-1',
      scanJobId: 'job-1',
      startedAt: 1000,
    })

    const landed = scenarioReducer(run, { type: 'scanSettled', outcome: 'completed' })
    expect(liveLoop(landed)?.step).toBe('live-loop/collect-metric')
    // The landed run is kept — the strip links back to what it changed.
    expect(scenarioScanArtifact(landed)?.scanJobId).toBe('job-1')

    const collect = scenarioReducer(landed, { type: 'collectStarted', metricId: 'm-1', at: 2000 })
    expect(liveLoop(collect)?.step).toBe('live-loop/collect-metric')
    expect(scenarioMetricArtifact(collect)).toEqual({ metricId: 'm-1', startedAt: 2000 })

    const collected = scenarioReducer(collect, { type: 'collectSettled', outcome: 'success' })
    expect(liveLoop(collected)?.step).toBe('live-loop/see-chart')

    const done = scenarioReducer(collected, { type: 'chartVisited', metricId: 'm-1' })
    expect(liveLoop(done)?.status).toBe('completed')
    expect(chapterStatus(done, 'live-loop')).toBe('completed')
  })

  it('does not mutate the state it is given', () => {
    const before = watching()
    const snapshot = structuredClone(before)
    scenarioReducer(before, { type: 'scanSettled', outcome: 'completed' })
    expect(before).toEqual(snapshot)
  })
})

describe('scenarioReducer — live-loop regressions', () => {
  it('sends a failed run back to run-scan with a hint and no dead artifact', () => {
    const state = scenarioReducer(watching(), { type: 'scanSettled', outcome: 'failed' })
    expect(liveLoop(state)).toEqual({
      status: 'active',
      step: 'live-loop/run-scan',
      hint: 'scan-failed',
    })
  })

  it('reports a job that vanished under a demo reset as stale', () => {
    const state = scenarioReducer(watching(), { type: 'scanSettled', outcome: 'stale' })
    expect(liveLoop(state)?.hint).toBe('scan-stale')
    expect(scenarioScanArtifact(state)).toBeUndefined()
  })

  it('keeps a failed collect on collect-metric and drops the metric', () => {
    const state = scenarioReducer(collecting(), { type: 'collectSettled', outcome: 'error' })
    expect(liveLoop(state)?.step).toBe('live-loop/collect-metric')
    expect(liveLoop(state)?.hint).toBe('collect-failed')
    expect(scenarioMetricArtifact(state)).toBeUndefined()
  })

  it('hands a timed-out scan watch back to run-scan', () => {
    const state = scenarioReducer(watching(), { type: 'watchTimedOut' })
    expect(liveLoop(state)?.step).toBe('live-loop/run-scan')
    expect(liveLoop(state)?.hint).toBe('watch-timeout')
  })

  it('ignores a timeout when nothing is being watched', () => {
    const idle = initialScenarioState()
    expect(scenarioReducer(idle, { type: 'watchTimedOut' })).toEqual(idle)
  })

  it('ignores live-loop machinery while another chapter is active', () => {
    const branches = scenarioReducer(watching(), { type: 'startChapter', chapter: 'branches' })
    const late = scenarioReducer(branches, { type: 'scanSettled', outcome: 'completed' })
    // The poll resolving after a chapter switch must not touch live-loop.
    expect(late).toEqual(branches)
  })
})

describe('scenarioReducer — skipStep', () => {
  it('advances past the active step, clears live-loop watch artifacts, and completes on the last step', () => {
    const skipped = scenarioReducer(watching(), {
      type: 'skipStep',
      step: 'live-loop/watch-scan',
    })
    expect(liveLoop(skipped)?.step).toBe('live-loop/collect-metric')
    expect(scenarioScanArtifact(skipped)).toBeUndefined()
    expect(isScenarioWatching(skipped)).toBe(false)

    // A stale skip for a non-current step is ignored.
    expect(
      scenarioReducer(skipped, { type: 'skipStep', step: 'live-loop/watch-scan' }),
    ).toBe(skipped)

    // Skipping the last step marks the chapter completed.
    const atLast = scenarioReducer(skipped, {
      type: 'skipStep',
      step: 'live-loop/collect-metric',
    })
    const completed = scenarioReducer(atLast, {
      type: 'skipStep',
      step: 'live-loop/see-chart',
    })
    expect(liveLoop(completed)?.status).toBe('completed')
  })
})

describe('scenarioReducer — stepCompleted', () => {
  it('advances the active chapter one step at a time and completes at the end', () => {
    let state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'edit-event',
    })
    state = scenarioReducer(state, { type: 'stepCompleted', step: 'edit-event/open-editor' })
    expect(state.chapters['edit-event']?.step).toBe('edit-event/set-value')

    state = scenarioReducer(state, { type: 'stepCompleted', step: 'edit-event/set-value' })
    expect(state.chapters['edit-event']?.step).toBe('edit-event/set-token')

    state = scenarioReducer(state, { type: 'stepCompleted', step: 'edit-event/set-token' })
    expect(state.chapters['edit-event']?.step).toBe('edit-event/save')

    state = scenarioReducer(state, { type: 'stepCompleted', step: 'edit-event/save' })
    expect(state.chapters['edit-event']?.status).toBe('completed')
    expect(isScenarioActive(state)).toBe(false)
  })

  it('remembers the visited editor path and deep-links later edit-event steps into it', () => {
    const editorPath = `/p/${SLUG}/events/all/ev-1/edit`
    let state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'edit-event',
    })
    state = scenarioReducer(state, {
      type: 'stepCompleted',
      step: 'edit-event/open-editor',
      path: editorPath,
    })
    expect(state.chapters['edit-event']?.artifacts?.editorPath).toBe(editorPath)

    // set-value and save lead back into the editor the user actually opened,
    // not at the events list — a surface that cannot host their controls.
    const steps = buildChapterSteps(SLUG, 'edit-event', state)
    expect(at(steps, 1).to).toBe(editorPath)
    expect(at(steps, 2).to).toBe(editorPath)
  })

  it('falls back to the events list while no editor has been visited', () => {
    const steps = buildChapterSteps(SLUG, 'edit-event', initialScenarioState())
    expect(at(steps, 1).to).toBe(`/p/${SLUG}/events`)
    expect(at(steps, 2).to).toBe(`/p/${SLUG}/events`)
  })

  it('drops a notify for a step that is not the current one, so nothing skips ahead', () => {
    const state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'edit-event',
    })
    const stray = scenarioReducer(state, { type: 'stepCompleted', step: 'edit-event/save' })
    expect(stray).toEqual(state)
  })

  it("drops a notify for another chapter's step entirely", () => {
    const state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'variables',
    })
    const stray = scenarioReducer(state, { type: 'stepCompleted', step: 'branches/comment' })
    expect(stray).toEqual(state)
  })

  it('ignores every progress event while no chapter is active', () => {
    const dismissed = scenarioReducer(initialScenarioState(), {
      type: 'dismissChapter',
      chapter: 'live-loop',
    })
    expect(
      scenarioReducer(dismissed, { type: 'stepCompleted', step: 'live-loop/run-scan' }),
    ).toEqual(dismissed)
  })
})

describe('scenarioReducer — chapter lifecycle', () => {
  it('startChapter opens a fresh chapter on its first step', () => {
    const state = scenarioReducer(watching(), {
      type: 'startChapter',
      chapter: 'branches',
    })
    expect(state.activeChapter).toBe('branches')
    expect(state.chapters.branches).toEqual({ status: 'active', step: 'branches/open-branches' })
    // The chapter that was running keeps its progress untouched, but is paused
    // (dismissed) so only one chapter ever holds status 'active'.
    expect(state.chapters['live-loop']?.status).toBe('dismissed')
    expect(state.chapters['live-loop']?.step).toBe('live-loop/watch-scan')
    expect(scenarioScanArtifact(state)).toEqual({
      scanConfigId: 'sc-1',
      scanJobId: 'job-1',
      startedAt: 1000,
    })
  })

  it('startChapter resumes a dismissed chapter where it left off', () => {
    const state = scenarioReducer(watching(), { type: 'dismissChapter', chapter: 'live-loop' })
    expect(state.activeChapter).toBeNull()

    const resumed = scenarioReducer(state, { type: 'startChapter', chapter: 'live-loop' })
    expect(resumed.chapters['live-loop']?.step).toBe('live-loop/watch-scan')
    expect(resumed.chapters['live-loop']?.status).toBe('active')
  })

  it('startChapter on a completed chapter starts it over', () => {
    let state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'explore',
    })
    for (const step of CHAPTER_STEP_IDS.explore) {
      state = scenarioReducer(state, { type: 'stepCompleted', step })
    }
    expect(state.chapters.explore?.status).toBe('completed')

    const again = scenarioReducer(state, { type: 'startChapter', chapter: 'explore' })
    expect(again.chapters.explore).toEqual({ status: 'active', step: 'explore/visit-coverage' })
  })

  it('restartChapter always starts from the first step', () => {
    const restarted = scenarioReducer(watching(), {
      type: 'restartChapter',
      chapter: 'live-loop',
    })
    expect(restarted.chapters['live-loop']).toEqual({
      status: 'active',
      step: 'live-loop/run-scan',
    })
  })

  it('marks the scenario engaged once the user starts or restarts a chapter', () => {
    expect(initialScenarioState().engaged).toBeUndefined()
    const started = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'live-loop',
    })
    expect(started.engaged).toBe(true)
    // Still on the first step — the step alone cannot tell the two apart.
    expect(started.chapters['live-loop']?.step).toBe('live-loop/run-scan')
    expect(
      scenarioReducer(initialScenarioState(), { type: 'restartChapter', chapter: 'live-loop' }).engaged,
    ).toBe(true)
    // Kept through later events, and through a reload.
    const dismissed = scenarioReducer(started, { type: 'dismissChapter', chapter: 'live-loop' })
    expect(dismissed.engaged).toBe(true)
    writeScenarioState(SLUG, dismissed)
    expect(readScenarioState(SLUG).engaged).toBe(true)
  })

  it('dismissChapter on a completed chapter clears the pointer but keeps it completed', () => {
    let state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'explore',
    })
    for (const step of CHAPTER_STEP_IDS.explore) {
      state = scenarioReducer(state, { type: 'stepCompleted', step })
    }
    expect(state.chapters.explore?.status).toBe('completed')

    const dismissed = scenarioReducer(state, { type: 'dismissChapter', chapter: 'explore' })
    expect(dismissed.activeChapter).toBeNull()
    // Putting the victory strip away never demotes a finished chapter — the
    // picker keeps showing it Completed and nextChapterId keeps skipping it.
    expect(dismissed.chapters.explore?.status).toBe('completed')
  })

  it('dismissChapter is per-chapter and clears the active pointer only for itself', () => {
    let state = scenarioReducer(liveLoopStart(), {
      type: 'startChapter',
      chapter: 'variables',
    })
    state = scenarioReducer(state, { type: 'dismissChapter', chapter: 'live-loop' })
    expect(state.activeChapter).toBe('variables')
    expect(state.chapters['live-loop']?.status).toBe('dismissed')

    state = scenarioReducer(state, { type: 'dismissChapter', chapter: 'variables' })
    expect(state.activeChapter).toBeNull()
    expect(isScenarioActive(state)).toBe(false)
  })
})

describe('progress helpers', () => {
  it('reports the step index within the active chapter', () => {
    expect(scenarioStepIndex(initialScenarioState())).toBe(0)
    expect(scenarioStepIndex(watching())).toBe(1)
    expect(scenarioStepIndex(collecting())).toBe(2)
  })

  it('is watching only while a user-started artifact is in flight', () => {
    expect(isScenarioWatching(initialScenarioState())).toBe(false)
    expect(isScenarioWatching(watching())).toBe(true)
    expect(isScenarioWatching(collecting())).toBe(true)
    const landed = scenarioReducer(watching(), { type: 'scanSettled', outcome: 'completed' })
    expect(isScenarioWatching(landed)).toBe(false)
  })

  it('offers the next not-completed chapter in order, and null when all are done', () => {
    let state = initialScenarioState()
    expect(nextChapterId(state)).toBe('added-to-project')

    // Complete every chapter; the offer walks the order and then dries up.
    for (const chapter of CHAPTER_IDS) {
      state = scenarioReducer(state, { type: 'startChapter', chapter })
      for (const step of CHAPTER_STEP_IDS[chapter]) {
        state = scenarioReducer(state, { type: 'stepCompleted', step })
      }
      expect(chapterStatus(state, chapter)).toBe('completed')
    }
    expect(nextChapterId(state)).toBeNull()
  })

  it('wraps the next-chapter offer past the end of the order', () => {
    let state = initialScenarioState()
    // Complete everything except edit-event, ending with live-loop active.
    for (const chapter of CHAPTER_IDS.filter((id) => id !== 'edit-event')) {
      state = scenarioReducer(state, { type: 'startChapter', chapter })
      for (const step of CHAPTER_STEP_IDS[chapter]) {
        state = scenarioReducer(state, { type: 'stepCompleted', step })
      }
    }
    expect(state.activeChapter).toBe('live-loop')
    expect(nextChapterId(state)).toBe('edit-event')
  })
})

describe('buildChapterSteps and the seeded deep links', () => {
  it('deep-links live-loop steps against the collected artifacts', () => {
    const fresh = buildChapterSteps(SLUG, 'live-loop', initialScenarioState())
    expect(fresh.map((s) => s.id)).toEqual([...CHAPTER_STEP_IDS['live-loop']])
    expect(fresh[0].to).toBe('/p/acme/scans')

    const run = buildChapterSteps(SLUG, 'live-loop', watching())
    expect(at(run, 1).to).toBe('/p/acme/scans/sc-1')

    const ready = scenarioReducer(collecting(), { type: 'collectSettled', outcome: 'success' })
    expect(at(buildChapterSteps(SLUG, 'live-loop', ready), 3).to).toBe('/p/acme/monitoring/metric/m-1')
  })

  it('gives every chapter steps with titles, instructions and a destination', () => {
    for (const chapter of CHAPTER_IDS) {
      const steps = buildChapterSteps(SLUG, chapter, initialScenarioState())
      expect(steps.map((s) => s.id)).toEqual([...CHAPTER_STEP_IDS[chapter]])
      for (const step of steps) {
        expect(step.title).not.toBe('')
        expect(step.instruction).not.toBe('')
        expect(step.to.startsWith(`/p/${SLUG}/`)).toBe(true)
      }
    }
  })

  it('coaches meaning-first search with the curated examples', () => {
    const steps = buildChapterSteps(SLUG, 'explore', initialScenarioState())
    const useSearch = steps.find((step) => step.id === 'explore/use-search')
    expect(useSearch?.instruction).toContain('Ctrl K')
    expect(useSearch?.instruction).toContain('⌘K')
    expect(useSearch?.instruction).toContain('purchase funnel')
    expect(useSearch?.instruction).toContain('money back')
  })

  it('activeScenarioStep returns the active chapter’s current step', () => {
    expect(activeScenarioStep(SLUG, watching()).id).toBe('live-loop/watch-scan')
    const branches = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'branches',
    })
    expect(activeScenarioStep(SLUG, branches).id).toBe('branches/open-branches')
  })

  it('buildChapterList carries status and the first-step link for the picker', () => {
    const list = buildChapterList(SLUG, watching())
    expect(list.map((entry) => entry.id)).toEqual([...CHAPTER_IDS])
    const last = at(list, list.length - 1)
    expect(last.id).toBe('live-loop')
    expect(last.status).toBe('active')
    expect(at(list, 0).status).toBe('not_started')
    expect(last.to).toBe('/p/acme/scans')
  })
})

describe('stepCompletedByPath — consecutive steps never share an arrival path', () => {
  // The provider advances on arrival during render, one step per render. Two
  // consecutive steps completed by the same path would skip the second one the
  // moment the first landed, before the user ever saw it.
  const samplePaths = [
    `/p/${SLUG}/events/all/ev-1/edit`,
    `/p/${SLUG}/events/all/ev-1`,
    `/p/${SLUG}/variables`,
    `/p/${SLUG}/branches`,
    `/p/${SLUG}/branches/br-1`,
    `/p/${SLUG}/reconciliation`,
    `/p/${SLUG}/alerting`,
    `/p/${SLUG}/coverage`,
    `/p/${SLUG}/monitoring/event/ev-1`,
    `/p/${SLUG}/monitoring/metric/m-1`,
    `/p/${SLUG}/anomalies`,
    `/p/${SLUG}/overview`,
    `/p/${SLUG}/scans`,
    // Every link the chapters themselves hand out.
    ...CHAPTER_IDS.flatMap((chapterId) =>
      buildChapterSteps(SLUG, chapterId, initialScenarioState()).map((step) => at(step.to.split('?'), 0)),
    ),
  ]

  const pairs = CHAPTER_IDS.flatMap((chapterId) =>
    CHAPTER_STEP_IDS[chapterId].slice(1).map((next, index) => {
      const current = at(CHAPTER_STEP_IDS[chapterId], index)
      return [current, next] as const
    }),
  )

  it.each(pairs)('%s and %s', (current, next) => {
    const shared = samplePaths.filter(
      (pathname) =>
        stepCompletedByPath(SLUG, current, pathname) && stepCompletedByPath(SLUG, next, pathname),
    )
    expect(shared).toEqual([])
  })
})

describe('stepCompletedByPath — arrival completes deep-link steps', () => {
  it.each([
    ['edit-event/open-editor', `/p/${SLUG}/events/all/ev-1/edit`, true],
    ['edit-event/open-editor', `/p/${SLUG}/events`, false],
    ['variables/open-variables', `/p/${SLUG}/variables`, true],
    ['branches/open-branches', `/p/${SLUG}/branches`, true],
    ['reconcile/open-reconciliation', `/p/${SLUG}/reconciliation`, true],
    ['alerting/open-alerting', `/p/${SLUG}/alerting`, true],
    ['explore/visit-coverage', `/p/${SLUG}/coverage`, true],
    ['explore/visit-anomaly', `/p/${SLUG}/monitoring/event/ev-1`, true],
    ['explore/visit-anomaly', `/p/${SLUG}/anomalies`, false],
    // Mutation-notified steps never complete by path.
    ['edit-event/save', `/p/${SLUG}/events/all/ev-1/edit`, false],
    ['explore/use-search', `/p/${SLUG}/overview`, false],
  ] as const)('%s at %s -> %s', (step, pathname, expected) => {
    expect(stepCompletedByPath(SLUG, step, pathname)).toBe(expected)
  })
})

describe('the first chapters', () => {
  it('opens a fresh scenario on Find what broke, with live-loop last', () => {
    expect(CHAPTER_IDS[0]).toBe('find-what-broke')
    expect(CHAPTER_IDS.at(-1)).toBe('live-loop')
    expect(initialScenarioState().activeChapter).toBe('find-what-broke')
    expect(activeScenarioStep(SLUG, initialScenarioState()).id).toBe('find-what-broke/open-mismatch')
  })

  it('completes the mismatch step on the drilldown and the rest on the actions', () => {
    expect(stepCompletedByPath(SLUG, 'find-what-broke/open-mismatch', '/p/acme/monitoring/event/e-1')).toBe(true)
    expect(stepCompletedByPath(SLUG, 'find-what-broke/open-mismatch', '/p/acme/anomalies')).toBe(false)
    expect(stepCompletedByPath(SLUG, 'find-what-broke/see-slice', '/p/acme/monitoring/event/e-1')).toBe(false)
    expect(stepCompletedByPath(SLUG, 'find-what-broke/give-verdict', '/p/acme/monitoring/event/e-1')).toBe(false)
  })

  it('calls the thing on Anomalies an incident and measures it against usual volume', () => {
    // One noun for one thing: the Anomalies page lists incidents. The detector
    // judges a series by its own history; the tracking plan sets no volume.
    const steps = buildChapterSteps(SLUG, 'find-what-broke', initialScenarioState())
    const text = [
      CHAPTER_BLURBS['find-what-broke'],
      CHAPTER_BLURBS['live-loop'],
      ...steps.flatMap((step) => [step.title, step.instruction, step.cue ?? '']),
    ].join(' ')
    expect(text).not.toMatch(/mismatch/i)
    expect(text).not.toMatch(/plan expects/i)
    expect(steps[0].title).toBe('Open an incident')
    expect(steps[0].instruction).toContain('usual volume')
  })

  it('sends Watch to the event page the visitor found', () => {
    let state = scenarioReducer(initialScenarioState(), {
      type: 'startChapter',
      chapter: 'added-to-project',
    })
    const eventPath = '/p/acme/monitoring/event/e-7'
    expect(stepCompletedByPath(SLUG, 'added-to-project/find-event', eventPath)).toBe(true)
    expect(stepCompletedByPath(SLUG, 'added-to-project/find-event', '/p/acme/monitoring/event_type/t')).toBe(false)
    state = scenarioReducer(state, { type: 'stepCompleted', step: 'added-to-project/find-event', path: eventPath })
    state = scenarioReducer(state, { type: 'stepCompleted', step: 'added-to-project/open-signal' })
    const watch = activeScenarioStep(SLUG, state)
    expect(watch.id).toBe('added-to-project/watch')
    expect(watch.to).toBe(eventPath)
    state = scenarioReducer(state, { type: 'stepCompleted', step: 'added-to-project/watch' })
    expect(chapterStatus(state, 'added-to-project')).toBe('completed')
  })
})

describe('persistence', () => {
  it('round-trips a state carrying both artifacts', () => {
    const ready = scenarioReducer(collecting(), { type: 'collectSettled', outcome: 'success' })
    writeScenarioState(SLUG, ready)
    expect(readScenarioState(SLUG)).toEqual(ready)
  })

  it('round-trips multi-chapter progress', () => {
    let state = scenarioReducer(watching(), { type: 'startChapter', chapter: 'reconcile' })
    state = scenarioReducer(state, { type: 'stepCompleted', step: 'reconcile/open-reconciliation' })
    writeScenarioState(SLUG, state)
    expect(readScenarioState(SLUG)).toEqual(state)
  })

  it('starts fresh when nothing is stored', () => {
    expect(readScenarioState(SLUG)).toEqual(initialScenarioState())
  })

  it('migrates a valid v1 blob onto the live-loop chapter', () => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify({
        v: 1,
        status: 'active',
        step: 'watch-scan',
        scan: { scanConfigId: 'sc-1', scanJobId: 'job-1', startedAt: 1234 },
        hint: 'watch-timeout',
      }),
    )
    const migrated = readScenarioState(SLUG)
    expect(migrated.v).toBe(3)
    expect(migrated.activeChapter).toBe('live-loop')
    expect(migrated.chapters['live-loop']?.step).toBe('live-loop/watch-scan')
    expect(migrated.chapters['live-loop']?.hint).toBe('watch-timeout')
    expect(scenarioScanArtifact(migrated)).toEqual({
      scanConfigId: 'sc-1',
      scanJobId: 'job-1',
      startedAt: 1234,
    })
  })

  it('keeps a dismissed v1 run put away after migration', () => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify({ v: 1, status: 'dismissed', step: 'run-scan' }),
    )
    const migrated = readScenarioState(SLUG)
    expect(migrated.activeChapter).toBeNull()
    expect(migrated.chapters['live-loop']?.status).toBe('dismissed')
  })

  it('restarts legacy v2 edit progress without losing other chapters', () => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify({
        v: 2,
        activeChapter: 'edit-event',
        chapters: {
          'edit-event': {
            status: 'active',
            step: 'edit-event/set-value',
            artifacts: { editorPath: `/p/${SLUG}/events/all/home-screen-view/edit` },
          },
          variables: { status: 'completed', step: 'variables/see-drift' },
        },
      }),
    )

    expect(readScenarioState(SLUG)).toEqual({
      v: 3,
      activeChapter: 'edit-event',
      chapters: {
        'edit-event': { status: 'active', step: 'edit-event/open-editor' },
        variables: { status: 'completed', step: 'variables/see-drift' },
      },
    })
  })

  it('clears completed legacy v2 edit progress that still owns the pointer', () => {
    window.localStorage.setItem(
      KEY,
      JSON.stringify({
        v: 2,
        activeChapter: 'edit-event',
        chapters: {
          'edit-event': {
            status: 'completed',
            step: 'edit-event/save',
            artifacts: { editorPath: `/p/${SLUG}/events/all/home-screen-view/edit` },
          },
          variables: { status: 'completed', step: 'variables/see-drift' },
        },
      }),
    )

    expect(readScenarioState(SLUG)).toEqual({
      v: 3,
      activeChapter: null,
      chapters: {
        variables: { status: 'completed', step: 'variables/see-drift' },
      },
    })
  })

  it.each([
    ['corrupt JSON', 'not json at all'],
    ['a future version', JSON.stringify({ v: 999, activeChapter: null, chapters: {} })],
    ['a v1 blob with an unknown step', JSON.stringify({ v: 1, status: 'active', step: 'teleport' })],
    [
      'a v1 blob with a malformed artifact',
      JSON.stringify({ v: 1, status: 'active', step: 'watch-scan', scan: { scanJobId: 'j' } }),
    ],
    [
      'a v2 blob with an unknown chapter',
      JSON.stringify({
        v: 2,
        activeChapter: 'nope',
        chapters: { nope: { status: 'active', step: 'nope/step' } },
      }),
    ],
    [
      'a v2 blob whose step belongs to another chapter',
      JSON.stringify({
        v: 2,
        activeChapter: 'branches',
        chapters: { branches: { status: 'active', step: 'variables/see-drift' } },
      }),
    ],
    [
      'a v2 blob whose active pointer has no chapter state',
      JSON.stringify({ v: 2, activeChapter: 'branches', chapters: {} }),
    ],
    ['a non-object payload', JSON.stringify('run-scan')],
  ])('reads %s as a fresh scenario', (_label, raw) => {
    window.localStorage.setItem(KEY, raw)
    expect(readScenarioState(SLUG)).toEqual(initialScenarioState())
  })

  it('opens a returning visitor who never touched the old first chapter on the new one', () => {
    // Saved when live-loop opened every fresh scenario, before anyone acted.
    window.localStorage.setItem(KEY, JSON.stringify(liveLoopStart()))
    expect(readScenarioState(SLUG)).toEqual(initialScenarioState())
    expect(readScenarioState(SLUG).activeChapter).toBe('find-what-broke')
    // The same untouched run, from the v1 days.
    window.localStorage.setItem(KEY, JSON.stringify({ v: 1, status: 'active', step: 'run-scan' }))
    expect(readScenarioState(SLUG)).toEqual(initialScenarioState())
  })

  it.each([
    ['who started live-loop themselves', { ...liveLoopStart(), engaged: true }],
    [
      'with a hint on live-loop',
      {
        ...liveLoopStart(),
        chapters: { 'live-loop': { status: 'active', step: 'live-loop/run-scan', hint: 'scan-failed' } },
      },
    ],
    [
      'with another chapter done',
      {
        ...liveLoopStart(),
        chapters: {
          'live-loop': { status: 'active', step: 'live-loop/run-scan' },
          variables: { status: 'completed', step: 'variables/see-drift' },
        },
      },
    ],
  ])('keeps the stored progress of a returning visitor %s', (_label, stored) => {
    window.localStorage.setItem(KEY, JSON.stringify(stored))
    expect(readScenarioState(SLUG)).toEqual(stored)
  })

  it('keeps a returning visitor mid-way through live-loop on their step', () => {
    writeScenarioState(SLUG, watching())
    const read = readScenarioState(SLUG)
    expect(read.activeChapter).toBe('live-loop')
    expect(read.chapters['live-loop']?.step).toBe('live-loop/watch-scan')
    expect(activeScenarioStep(SLUG, read).title).toBe('Watch it land')
  })

  it('keeps each project on its own scenario', () => {
    writeScenarioState(SLUG, watching())
    expect(readScenarioState('other')).toEqual(initialScenarioState())
  })
})
