import { useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { MetaFieldDefinition } from '@/types'
import { planBranchesApi } from '@/api/planBranches'
import { branchTicket } from '@/lib/branchTicket'
import { planBranchesKey } from '@/lib/queryKeys'
import type { EventSeed } from '../duplicateEvent'
import type { EventDraft } from '../eventFormDraft'

// A branch named after a ticket pre-fills the meta field that links to it,
// once, on a new event; a field the reader has touched — typed into, or
// cleared before the branch list arrived — is never overwritten, which is
// why the check is for the KEY, not for a value. Off main
// there is no branch name to read.
export function useBranchTicketPrefill({
  slug,
  branchId,
  isNew,
  metaFields,
  seed,
  setDraft,
}: {
  slug: string
  branchId: string | null
  isNew: boolean
  metaFields: readonly MetaFieldDefinition[]
  seed: EventSeed | undefined
  setDraft: Dispatch<SetStateAction<EventDraft>>
}) {
  const branchesQuery = useQuery({
    queryKey: planBranchesKey(slug),
    queryFn: () => planBranchesApi.list(slug),
    enabled: isNew && branchId !== null,
  })
  const activeBranchName = branchesQuery.data?.items.find(b => b.id === branchId)?.name
  const ticket = useMemo(
    () => branchTicket(activeBranchName, metaFields),
    [activeBranchName, metaFields],
  )
  const ticketPrefilled = useRef(false)
  // What the prefill wrote, so the unsaved-changes check below does not count
  // the form's own suggestion as the author's input.
  const [prefilledTicket, setPrefilledTicket] = useState<{ fieldId: string; key: string } | null>(null)
  // A duplicate that copied a key for this field keeps it, and the form makes
  // no suggestion of its own: the copied value is the starting point, and
  // marking it as prefilled would read the untouched form as edited.
  const seedHasTicket = !!(seed && ticket && ticket.field.id in seed.metaValues)
  useEffect(() => {
    if (!isNew || !ticket || seedHasTicket || ticketPrefilled.current) return
    ticketPrefilled.current = true
    setDraft(prev =>
      ticket.field.id in prev.metaValues
        ? prev
        : { ...prev, metaValues: { ...prev.metaValues, [ticket.field.id]: [ticket.key] } },
    )
    setPrefilledTicket({ fieldId: ticket.field.id, key: ticket.key })
  }, [isNew, seedHasTicket, setDraft, ticket])

  return { activeBranchName, prefilledTicket }
}
