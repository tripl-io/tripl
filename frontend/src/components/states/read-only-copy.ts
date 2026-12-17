export type ReadOnlyWho = 'owner' | 'editor'

/**
 * The one sentence saying who can change what, so the notice reads the same
 * on every page. `readOnlyCopy('owner', 'change roles')` is
 * "Only owners can change roles." and `readOnlyCopy('editor')` is
 * "Only editors and owners can make changes here." Pass it as the children of
 * ReadOnlyNotice; omit the children for the generic viewer line.
 */
export function readOnlyCopy(who: ReadOnlyWho, action?: string): string {
  if (who === 'owner') return `Only owners can ${action ?? 'make changes here'}.`
  return `Only editors and owners can ${action ?? 'make changes here'}.`
}
