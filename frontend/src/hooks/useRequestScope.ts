import { useCallback, useLayoutEffect, useRef } from 'react'

export interface RequestTicket {
  /** False once the answer is no longer wanted: drop it instead of applying it. */
  isCurrent: () => boolean
}

/**
 * Tickets for requests whose late answers must not land on a screen that has
 * moved on. Take one with `begin()` before the await and check it after. It
 * expires on a newer `begin()`, on `cancel()`, when `scopeKey` changes (coming
 * back to the old scope does not revive it) and on unmount. The network request
 * itself is not aborted. Both functions are stable.
 */
export function useRequestScope(scopeKey: string): {
  begin: () => RequestTicket
  cancel: () => void
} {
  const generation = useRef(0)
  const live = useRef(false)

  useLayoutEffect(() => {
    live.current = true
    return () => {
      live.current = false
      generation.current += 1
    }
  }, [scopeKey])

  const begin = useCallback((): RequestTicket => {
    generation.current += 1
    const issued = generation.current
    return { isCurrent: () => live.current && generation.current === issued }
  }, [])

  const cancel = useCallback(() => {
    generation.current += 1
  }, [])

  return { begin, cancel }
}
