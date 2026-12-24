import { DuplicateHints } from '@/components/duplicates/DuplicateHints'
import { eventNameLabel } from '@/lib/eventName'
import type { DuplicateCheckResult } from '@/types'

export function DuplicateAcceptMessage({
  slug,
  name,
  duplicates,
}: {
  slug: string
  name: string
  duplicates: DuplicateCheckResult['duplicates']
}) {
  return (
    <>
      <p className="m-0">
        Accepting adds “{eventNameLabel(name)}” to the plan as an event of its own.
      </p>
      <DuplicateHints
        slug={slug}
        name={name}
        result={{ duplicates, lint: [], suggestion: null }}
      />
    </>
  )
}
