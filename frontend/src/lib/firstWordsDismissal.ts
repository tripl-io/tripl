/**
 * Whether this person closed Home's "Start with six words" card.
 *
 * Per person, not per project: the words are the product's, so someone who
 * has read them should not meet them again in the next project. Keyed on the
 * user id inside the active organization like every other per-person key.
 */

import { useSyncExternalStore } from 'react'
import { orgStorageKey } from '@/lib/activeOrg'

const STORAGE_PREFIX = 'tripl-first-words-dismissed:'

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

export function firstWordsDismissalKey(userId: string): string {
  return orgStorageKey(`${STORAGE_PREFIX}${userId}`)
}

export function isFirstWordsDismissed(userId: string): boolean {
  try {
    return localStorage.getItem(firstWordsDismissalKey(userId)) === '1'
  } catch {
    return false
  }
}

export function setFirstWordsDismissed(userId: string, dismissed: boolean): void {
  const key = firstWordsDismissalKey(userId)
  try {
    if (dismissed) localStorage.setItem(key, '1')
    else localStorage.removeItem(key)
  } catch {
    // Private mode or storage disabled: the choice just won't persist.
  }
  listeners.forEach((listener) => listener())
}

/** False until the user is known, so the card never flashes for a signed-out render. */
export function useFirstWordsDismissed(userId: string | undefined): boolean {
  return useSyncExternalStore(subscribe, () => (userId ? isFirstWordsDismissed(userId) : true))
}
