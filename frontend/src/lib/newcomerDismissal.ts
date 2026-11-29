/**
 * The newcomer card's "dismissed" flag, per person and per project.
 *
 * Its own flag rather than the getting-started checklist's: the checklist's is
 * per project, so on a shared machine one person closing it closed it for the
 * next. The newcomer card is about the reader ("You are a viewer in …"), so it
 * is keyed on the user as well as the project id, inside the active
 * organization like every other per-project key.
 */

import { useSyncExternalStore } from 'react'
import { orgStorageKey } from '@/lib/activeOrg'

const STORAGE_PREFIX = 'tripl-newcomer-dismissed:'

const listeners = new Set<() => void>()

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key.includes(STORAGE_PREFIX)) listener()
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', onStorage)
  }
}

export function newcomerDismissalKey(projectId: string, userId: string): string {
  return orgStorageKey(`${STORAGE_PREFIX}${projectId}:${userId}`)
}

export function isNewcomerDismissed(projectId: string, userId: string): boolean {
  try {
    return localStorage.getItem(newcomerDismissalKey(projectId, userId)) === '1'
  } catch {
    return false
  }
}

/** Dismiss, or bring back, the newcomer card for one person in one project. */
export function setNewcomerDismissed(projectId: string, userId: string, dismissed: boolean): void {
  const key = newcomerDismissalKey(projectId, userId)
  try {
    if (dismissed) localStorage.setItem(key, '1')
    else localStorage.removeItem(key)
  } catch {
    // Private mode or storage disabled: the choice just won't persist.
  }
  listeners.forEach((listener) => listener())
}

/** Whether this person has dismissed the card in this project; false until both ids are known. */
export function useNewcomerDismissed(projectId: string | undefined, userId: string | undefined): boolean {
  return useSyncExternalStore(subscribe, () =>
    projectId && userId ? isNewcomerDismissed(projectId, userId) : false,
  )
}
