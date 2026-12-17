import { useSyncExternalStore } from 'react'

/**
 * The page a guide is pointing the reader at in the sidebar, so the sidebar can
 * unfold More when that page's item is folded inside it.
 *
 * The demo guide rings the sidebar link that leads to its step's page, and the
 * product tour names the place a step's page sits ("More › Quality"); neither
 * can ring or name a row nobody can see. They live in other subtrees than the
 * sidebar, so they say where they point here instead of reaching into it.
 */

let revealedPath: string | null = null
const listeners = new Set<() => void>()

/** Point the sidebar at `path` (a full app path), or stop pointing with null. */
export function revealInSidebar(path: string | null): void {
  if (path === revealedPath) return
  revealedPath = path
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function snapshot(): string | null {
  return revealedPath
}

/** The path a guide is pointing at in the sidebar, or null. */
export function useSidebarReveal(): string | null {
  return useSyncExternalStore(subscribe, snapshot, snapshot)
}
