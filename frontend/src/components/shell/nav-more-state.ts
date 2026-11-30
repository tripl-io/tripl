import { useEffect, useState } from 'react'
import { LAST_PROJECT_SLUG_KEY } from '@/lib/activeOrg'

/** localStorage: '1' while the sidebar's More is unfolded, '0' while folded. */
export const NAV_MORE_OPEN_KEY = 'tripl-sidebar-more-open'

/**
 * Keys only a browser that has opened a project before holds: the last project
 * opened (per organization, so it may carry an `o:<org>:` prefix) and the
 * event-type list's fold under Events. Neither is written before a project's
 * sidebar has been on screen.
 */
const EARLIER_USE_KEYS = [LAST_PROJECT_SLUG_KEY, 'tripl-sidebar-event-types-expanded'] as const

function usedBefore(storage: Storage): boolean {
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index)
    if (key && EARLIER_USE_KEYS.some((known) => key === known || key.endsWith(`:${known}`))) {
      return true
    }
  }
  return false
}

/**
 * Whether More starts unfolded: as the reader left it, and on the first load
 * after the menu folded the rest away, unfolded for a browser that used the
 * product before — the pages they knew stay where they saw them — and folded
 * for a newcomer, who meets the five main pages.
 */
export function initialMoreOpen(): { open: boolean; remembered: boolean } {
  try {
    const stored = localStorage.getItem(NAV_MORE_OPEN_KEY)
    if (stored === '1' || stored === '0') return { open: stored === '1', remembered: true }
    return { open: usedBefore(localStorage), remembered: false }
  } catch {
    return { open: false, remembered: false }
  }
}

function remember(open: boolean): void {
  try {
    localStorage.setItem(NAV_MORE_OPEN_KEY, open ? '1' : '0')
  } catch {
    /* ignore */
  }
}

/**
 * More's fold. `pulled` is true while the page on screen, or the page a guide
 * points at, is inside More: then it unfolds itself, once per new page, and
 * the reader can still fold it again. Only the reader's own toggle is
 * remembered; the first load's default is written once, so it is decided once.
 */
export function useNavMoreOpen(pulled: boolean, pullKey: string): [boolean, () => void] {
  const [initial] = useState(initialMoreOpen)
  const [open, setOpen] = useState(initial.open || pulled)
  const [lastPull, setLastPull] = useState(pulled ? pullKey : null)
  const pull = pulled ? pullKey : null
  if (pull !== lastPull) {
    setLastPull(pull)
    if (pull !== null && !open) setOpen(true)
  }
  useEffect(() => {
    if (!initial.remembered) remember(initial.open)
  }, [initial])
  const toggle = () => {
    remember(!open)
    setOpen(!open)
  }
  return [open, toggle]
}
