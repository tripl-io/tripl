/**
 * The project's "Start here" note: the one a newcomer should read first.
 *
 * Not a model of its own, a convention on the docs the project already has: a
 * project note at `start-here.md`, or one titled "Start here", wherever it
 * sits. The docs tree lists only the notes the caller may read (a private or
 * restricted note is left out by the server), so finding it in the tree is
 * also the answer to "may this person open it".
 */

import type { DocSummary } from '@/types/docs'

export const START_HERE_PATH = 'start-here.md'
const START_HERE_TITLE = 'start here'

/** The project's Start here note, or null when it has none the reader may open. */
export function findStartHereNote(docs: readonly DocSummary[] | undefined): DocSummary | null {
  if (!docs) return null
  const project = docs.filter((doc) => doc.scope === 'project')
  return (
    project.find((doc) => doc.path.toLowerCase() === START_HERE_PATH) ??
    project.find((doc) => doc.title.trim().toLowerCase() === START_HERE_TITLE) ??
    null
  )
}
