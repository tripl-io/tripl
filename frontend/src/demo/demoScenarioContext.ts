/**
 * Context for the coached demo scenario.
 *
 * Two contexts, deliberately: the surfaces that merely *report* an action
 * ("the user's run was accepted") must not re-render every time the scenario
 * advances, so the actions live apart from the state.
 *
 * Both default to an inert value. A page wrapped by no provider — every
 * non-demo project — therefore needs no conditionals: it calls the same hooks
 * and they do nothing.
 */

import { createContext, useCallback, useContext, useMemo, useState } from 'react'
import type { Project, ScanJob } from '@/types'
// Types only: this module is on the first load (the palette and every page
// import it), and the model behind these types loads with the scenario runtime,
// only for a demo project.
import type {
  ChapterId,
  ChapterListEntry,
  ScenarioState,
  ScenarioStep,
  ScenarioStepId,
} from './scenarioModel'

/** The artifacts the scenario is bound to, or nulls when there is no scenario. */
export interface ScenarioArtifacts {
  scanConfigId: string | null
  scanJobId: string | null
  metricId: string | null
}

export interface DemoScenarioValue {
  /**
   * There is a ready demo project to coach at all. Distinguishes "the chapter
   * is finished or dismissed" (still a demo — offer the picker) from "there
   * is no scenario here" (a real project, or no provider).
   */
  available: boolean
  /** False for non-demo projects, a demo still seeding, and no running chapter. */
  active: boolean
  state: ScenarioState
  /** The chapter the user is in — completed and dismissed chapters keep it set
   *  until another one starts, so the strip can offer restart / next. */
  activeChapter: ChapterId | null
  /** The step the user is on. Meaningless unless `active`. */
  step: ScenarioStep
  /** The ACTIVE chapter's steps (live-loop's as the inert fallback). */
  steps: ScenarioStep[]
  /** Every chapter with its status and first-step deep link — the picker's data. */
  chapters: ChapterListEntry[]
  /** The chapter to offer once one lands; null when everything is completed. */
  nextChapter: ChapterListEntry | null
  /** True while an artifact the user started is still being watched. */
  isWatching: boolean
  /** The user asked for the on-surface callouts to be quiet, without giving up the scenario. */
  hintsMuted: boolean
  /** What the running scenario is bound to; all null unless `active`. */
  artifacts: ScenarioArtifacts
}

export interface DemoScenarioActions {
  /** The user's own run was accepted — bind live-loop to the job it created. */
  notifyScanRunStarted: (job: ScanJob) => void
  /** The user's own collect was accepted for this metric. */
  notifyMetricCollectStarted: (metricId: string) => void
  /**
   * A notify-driven step landed: the mutation the user performed succeeded, or
   * the surface the step points at was reached. Inert unless the scenario is
   * active and this is the active chapter's CURRENT step — the reducer drops
   * everything else, so stray notifies can never skip ahead (the same
   * guarantee notifyScanRunStarted carries).
   */
  notifyStepCompleted: (step: ScenarioStepId) => void
  /** Skip the active chapter's current step when its control cannot be used. */
  skipStep: (step: ScenarioStepId) => void
  /** Start (or resume) a chapter — the picker's click. */
  startChapter: (chapter: ChapterId) => void
  /** Restart a chapter from its first step. */
  restartChapter: (chapter: ChapterId) => void
  /** Put one chapter away; the rest keep their progress. */
  dismissChapter: (chapter: ChapterId) => void
  muteHints: () => void
  /** Undo a mute without restarting the chapter — muting is not a one-way door
   *  for the rest of the session. */
  unmuteHints: () => void
  /** Drop every chapter's progress. A re-seeded demo is a fresh demo, so the
   *  banner's Reset must not leave the coaching claiming completed chapters
   *  against data that no longer exists. */
  resetScenario: () => void
}

const NO_ARTIFACTS: ScenarioArtifacts = { scanConfigId: null, scanJobId: null, metricId: null }

/**
 * Written out rather than built by the model, so that the model stays off the
 * first load. It is what the model's own fresh state resolves to — the first
 * chapter's first step — with the resolved lists left empty: nothing reads them while
 * `available` is false.
 */
export const INERT_SCENARIO: DemoScenarioValue = {
  available: false,
  active: false,
  state: {
    v: 3,
    activeChapter: 'find-what-broke',
    chapters: { 'find-what-broke': { status: 'active', step: 'find-what-broke/open-mismatch' } },
  },
  activeChapter: null,
  step: { id: 'find-what-broke/open-mismatch', title: '', instruction: '', to: '', ctaLabel: '' },
  steps: [],
  chapters: [],
  nextChapter: null,
  isWatching: false,
  hintsMuted: false,
  artifacts: NO_ARTIFACTS,
}

export const INERT_ACTIONS: DemoScenarioActions = {
  notifyScanRunStarted: () => {},
  notifyMetricCollectStarted: () => {},
  notifyStepCompleted: () => {},
  skipStep: () => {},
  startChapter: () => {},
  restartChapter: () => {},
  dismissChapter: () => {},
  muteHints: () => {},
  unmuteHints: () => {},
  resetScenario: () => {},
}

/**
 * Which steps currently have a visible coach mark mounted somewhere on the
 * page. The strip and the guide host read this to notice when the control the
 * step is coaching towards is not actually on screen (filtered out, other
 * tab, below a collapsed section) and to say so instead of pointing at
 * nothing.
 *
 * Keyed by step id, or by `entryPresenceKey(step)` for a mark pointing at the
 * way back to a step's surface (`ScenarioStep.entry`).
 */
export interface CoachPresence {
  present: ReadonlySet<string>
  report: (key: string, mounted: boolean) => void
}

/** The presence key of a mark coaching as the way back to `step`'s surface. */
export function entryPresenceKey(step: ScenarioStepId): string {
  return `${step}@entry`
}

/**
 * The presence key of a mark on `step`'s second gesture — the menu item or
 * the dialog's button its control opens (`ScenarioCoachMark`'s `followUp`).
 */
export function followUpPresenceKey(step: ScenarioStepId): string {
  return `${step}@then`
}

export const INERT_COACH_PRESENCE: CoachPresence = {
  present: new Set<string>(),
  report: () => {},
}

export const DemoScenarioContext = createContext<DemoScenarioValue>(INERT_SCENARIO)
export const DemoScenarioActionsContext = createContext<DemoScenarioActions>(INERT_ACTIONS)
export const CoachPresenceContext = createContext<CoachPresence>(INERT_COACH_PRESENCE)

export function useDemoScenario(): DemoScenarioValue {
  return useContext(DemoScenarioContext)
}

export function useDemoScenarioActions(): DemoScenarioActions {
  return useContext(DemoScenarioActionsContext)
}

export function useCoachPresence(): CoachPresence {
  return useContext(CoachPresenceContext)
}

/**
 * The ids a surface needs to point a coach mark at the *right* row: the run the
 * scenario is watching, not any of the runs the demo's tick keeps producing.
 * Deliberately narrow — pages get artifact ids, never the step machine.
 */
export function useScenarioArtifacts(): ScenarioArtifacts {
  return useDemoScenario().artifacts
}

/**
 * A demo worth coaching: a demo project that has finished seeding. A demo still
 * seeding has nothing to coach yet; a project that is not a demo never does.
 * `generation_status` is absent on older payloads, where a listed project is by
 * definition already built.
 */
export function isCoachableDemo(project: Project | undefined): boolean {
  return Boolean(project?.is_demo) && (project?.generation_status ?? 'ready') === 'ready'
}

/** The coach-presence set and its reporter, for a provider to hand down. */
export function useCoachPresenceState(): CoachPresence {
  // Which steps have a visible coach mark mounted right now. A Set, not a
  // counter: marks for one step live on one surface and unmount together.
  const [presentSteps, setPresentSteps] = useState<ReadonlySet<string>>(() => new Set())

  const report = useCallback((key: string, mounted: boolean) => {
    setPresentSteps((prev) => {
      if (prev.has(key) === mounted) return prev
      const next = new Set(prev)
      if (mounted) next.add(key)
      else next.delete(key)
      return next
    })
  }, [])

  return useMemo(() => ({ present: presentSteps, report }), [presentSteps, report])
}
