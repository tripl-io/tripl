import { Suspense, createElement, type ComponentType } from 'react'
import { lazyWithReload } from '@/lib/lazyWithReload'
import type { ScenarioCoachOverlayProps } from './ScenarioCoachOverlay'

let loadedOverlay: ComponentType<ScenarioCoachOverlayProps> | null = null

export function registerScenarioCoachOverlay(
  component: ComponentType<ScenarioCoachOverlayProps>,
): void {
  loadedOverlay = component
}

export function loadScenarioCoachOverlay() {
  return import('./ScenarioCoachOverlay').then((mod) => {
    loadedOverlay = mod.default
    return mod
  })
}

const LazyScenarioCoachOverlay = lazyWithReload(loadScenarioCoachOverlay)

export function ScenarioCoachOverlaySlot(props: ScenarioCoachOverlayProps) {
  if (loadedOverlay) return createElement(loadedOverlay, props)
  return createElement(
    Suspense,
    { fallback: null },
    createElement(LazyScenarioCoachOverlay, props),
  )
}

/** Clears the cached component so tests can exercise the lazy Suspense path. */
export function resetLoadedScenarioCoachOverlayForTest(): void {
  loadedOverlay = null
}
