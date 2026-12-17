/**
 * A note usually opens with `# Title`, the same words as the header above it:
 * the title then showed in the crumb, the header and the body. Only a first
 * heading that repeats the title is dropped, so a note's own structure stays.
 */
export function withoutTitleHeading(body: string, title: string): string {
  const match = /^\s*#\s+(.+?)\s*(?:\r?\n|$)/.exec(body)
  if (!match || match[1]!.trim().toLowerCase() !== title.trim().toLowerCase()) return body
  return body.slice(match[0].length).replace(/^\s*\n/, '')
}
