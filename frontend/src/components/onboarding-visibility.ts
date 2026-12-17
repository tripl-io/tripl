import {
  buildOnboardingSteps,
  onboardingProgress,
  type OnboardingStepId,
} from '@/components/onboarding-steps'
import type { ProjectSummary } from '@/types'
import { useCanWriteProject, useIsOwner } from '@/lib/permissions'
import { useOnboardingDismissed } from '@/lib/onboardingDismissal'

// Steps a mature owner can legitimately leave undone forever. Alerting is opt-in:
// a high-coverage project that never wires up a destination should not be nagged
// by a checklist that, by design, can never reach 4 of 4.
export const OPTIONAL_STEP_IDS: ReadonlySet<OnboardingStepId> = new Set<OnboardingStepId>(['alert'])

// Reconciliation coverage (implemented ÷ active planned events) at/above this
// ratio marks a project as genuinely established rather than mid-onboarding.
export const MATURE_COVERAGE_RATIO = 0.8

/** Reconciliation coverage: share of active planned events actually arriving. */
export function coverageRatio(summary: ProjectSummary): number {
  if (summary.active_event_count <= 0) return 0
  return summary.implemented_event_count / summary.active_event_count
}

/**
 * Whether the checklist is on screen for these inputs: false for a demo, before
 * the summary loads, once dismissed, for a viewer, and once it hides itself
 * (all steps done, or an established project with only optional steps left).
 * Home gates its other onboarding blocks on this.
 */
export function useOnboardingChecklistVisible(
  slug: string,
  projectId: string | undefined,
  summary: ProjectSummary | undefined,
  sourceCount: number,
  isDemo?: boolean,
): boolean {
  const isOwner = useIsOwner()
  const canWriteHere = useCanWriteProject()
  const dismissed = useOnboardingDismissed(slug, projectId)
  if (isDemo || !summary || dismissed || !canWriteHere) return false
  const steps = buildOnboardingSteps(slug, summary, sourceCount)
  const { completed, total } = onboardingProgress(steps, isOwner)
  const remaining = steps.filter((s) => (isOwner || !s.ownerOnly) && !s.done)
  const onlyOptionalRemains =
    remaining.length > 0 && remaining.every((s) => OPTIONAL_STEP_IDS.has(s.id))
  const isEstablished = onlyOptionalRemains && coverageRatio(summary) >= MATURE_COVERAGE_RATIO
  const scanWaitsOnOwner = !isOwner && steps.some((s) => s.id === 'scan' && s.ownerOnly && !s.done)
  return scanWaitsOnOwner || !(completed >= total || isEstablished)
}
