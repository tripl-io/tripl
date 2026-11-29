/**
 * Copyable hand-offs for a member who reached a first-scan step only an owner
 * can do. Addressed to the owner; tripl sends nothing itself.
 */

/** No data source yet: the owner connects one, then creates the first scan. */
export function ownerConnectSourceInstructions(pageUrl: string): string {
  return [
    'Could you connect our warehouse to tripl? I can not do it without the owner role.',
    '',
    `1. Open ${pageUrl}`,
    '2. Click "Connect a data source" and add the warehouse connection. A read-only user is enough.',
    '3. Click "New scan", pick the source and the events table, and check the preview.',
    '',
    "tripl checks our team's tracking plan against the events that arrive in the warehouse and posts to our channel when something breaks.",
  ].join('\n')
}

/** A data source exists but no scan reads it yet. */
export function ownerFirstScanInstructions(pageUrl: string): string {
  return [
    'Could you create the first scan in tripl? I can not do it without the owner role.',
    '',
    `1. Open ${pageUrl}`,
    '2. Click "New scan", pick the source and the events table.',
    '3. Click "Load preview", check what it would create, and create the scan.',
    '',
    "tripl checks our team's tracking plan against the events that arrive in the warehouse and posts to our channel when something breaks.",
  ].join('\n')
}
