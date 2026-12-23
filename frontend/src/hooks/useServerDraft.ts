import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from 'react'
import { rebaseDraft, type RebaseOptions } from '@/lib/draftRebase'

/**
 * A form draft that follows the server object it edits. When a refetch brings a
 * new object, fields the user has not touched adopt it and edited ones stay.
 *
 * `source` must be the query's own object (or null for a create form), never one
 * built during render: its identity is what says the server data changed.
 * Key the component by the entity's id, so one entity's draft is never rebased
 * onto another. `toDraft` may mint ids: it runs only on mount and per new source.
 */
export function useServerDraft<S, T extends object>(
  source: S,
  toDraft: (source: S) => T,
  options?: RebaseOptions<T>,
): {
  draft: T
  /** The server value the draft is compared with: diff against this, not against `source`. */
  base: T
  setDraft: Dispatch<SetStateAction<T>>
  patch: (next: Partial<T>) => void
  /** Drop the edits; with `to`, start over from that value instead. */
  reset: (to?: T) => void
  /**
   * The save of `sent` succeeded. Call it before the refetch it triggers lands.
   * `saved` is the server's answer as a draft, when it may differ from `sent`.
   * Anything typed while the save was in flight stays a draft.
   */
  settle: (sent: T, saved?: T) => void
} {
  const [stored, setState] = useState(() => {
    const base = toDraft(source)
    return { source, base, draft: base }
  })
  let state = stored
  // Adjusted during render, not in an effect, so no frame shows the old values.
  if (!Object.is(source, stored.source)) {
    const base = toDraft(source)
    state = { source, base, draft: rebaseDraft(stored.draft, stored.base, base, options) }
    setState(state)
  }

  // Lets `settle` stay stable while callers pass `options` inline.
  const optionsRef = useRef(options)
  useLayoutEffect(() => {
    optionsRef.current = options
  }, [options])

  const setDraft = useCallback((action: SetStateAction<T>) => {
    setState((prev) => {
      const draft = typeof action === 'function' ? (action as (draft: T) => T)(prev.draft) : action
      return Object.is(draft, prev.draft) ? prev : { ...prev, draft }
    })
  }, [])

  const patch = useCallback((next: Partial<T>) => {
    setState((prev) => ({ ...prev, draft: { ...prev.draft, ...next } }))
  }, [])

  const reset = useCallback((to?: T) => {
    setState((prev) => {
      const base = to ?? prev.base
      return { ...prev, base, draft: base }
    })
  }, [])

  const settle = useCallback((sent: T, saved: T = sent) => {
    const current = optionsRef.current
    // `source` is left as it is: until the refetch lands the prop is still the
    // old object, and treating it as new would revert the save.
    setState((prev) => ({ ...prev, base: saved, draft: rebaseDraft(prev.draft, sent, saved, current) }))
  }, [])

  return { draft: state.draft, base: state.base, setDraft, patch, reset, settle }
}
