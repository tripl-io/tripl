import { useCallback, useRef, useState } from 'react'

/**
 * Which rows of one shared mutation have a write in flight.
 *
 * A mutation's `isPending` and `variables` describe only its LAST call, so a
 * second row's write made the first row read as idle again. Track the ids from
 * `onMutate` and `onSettled` instead.
 */
export function usePendingIds() {
  // The ref answers a handler that resumes after an await; the state renders.
  const inFlight = useRef(new Set<string>())
  const [pending, setPending] = useState<ReadonlySet<string>>(() => new Set())
  const start = useCallback((id: string) => {
    inFlight.current.add(id)
    setPending(new Set(inFlight.current))
  }, [])
  const finish = useCallback((id: string) => {
    inFlight.current.delete(id)
    setPending(new Set(inFlight.current))
  }, [])
  const isInFlight = useCallback((id: string) => inFlight.current.has(id), [])
  return { pending, start, finish, isInFlight }
}
