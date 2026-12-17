/**
 * Whether the "Tour & chapters" dialog is open, per project.
 *
 * The dialog has one home: the demo banner, which is on every demo surface and
 * mounts the single ProductTour. The Overview's welcome panel (a different
 * subtree) only asks for it to open. It used to mount a second copy of the
 * tour, whose state then drifted from the banner's. A subscribable store, like
 * the welcome dismissal, so both ends share it without a context.
 */

import { useSyncExternalStore } from 'react'

let openSlug: string | null = null
const listeners = new Set<() => void>()

function emit(): void {
  for (const listener of listeners) listener()
}

/** Open (or close, with `open: false`) the tour dialog for `slug`. */
export function setTourOpen(slug: string, open: boolean): void {
  if (open) {
    if (openSlug === slug) return
    openSlug = slug
  } else {
    if (openSlug !== slug) return
    openSlug = null
  }
  emit()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useTourOpen(slug: string): boolean {
  return useSyncExternalStore(
    subscribe,
    () => openSlug === slug,
    () => false,
  )
}
