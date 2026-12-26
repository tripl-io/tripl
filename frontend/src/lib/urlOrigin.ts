/**
 * Where a stored secret is sent, for the edit forms that must ask for it again
 * when that changes. Mirrors backend `services/settings/secret_origin.py`: the API
 * refuses to keep a write-only secret (a Jira token, a webhook's secret header,
 * a warehouse password) for an endpoint whose origin moved, so the form asks
 * before it sends instead of surfacing that refusal.
 *
 * Only scheme, host and port count, the way the network sees them:
 * `https://Acme.atlassian.net.:443/jira` is `https://acme.atlassian.net`.
 */

/** A host as DNS reads it: case-insensitive, the root's trailing dot dropped. */
export function normalizeHost(host: string): string {
  return host.trim().toLowerCase().replace(/\.+$/, '')
}

/** `scheme://host[:port]` of `value`, the default port left out; null when it is not a URL. */
export function urlOrigin(value: string | null | undefined): string | null {
  const text = (value ?? '').trim()
  if (!text) return null
  let parsed: URL
  try {
    parsed = new URL(text)
  } catch {
    return null
  }
  if (!parsed.host) return null
  // `URL` already lowercases the host and drops a scheme's default port; the
  // trailing dot it keeps.
  const host = parsed.hostname.replace(/\.+$/, '')
  return `${parsed.protocol}//${host}${parsed.port ? `:${parsed.port}` : ''}`
}

/** Whether `next` points somewhere other than `stored`. Two unreadable values compare as text. */
export function urlOriginChanged(stored: string | null | undefined, next: string | null | undefined): boolean {
  const before = urlOrigin(stored)
  const after = urlOrigin(next)
  if (before === null || after === null) return (stored ?? '').trim() !== (next ?? '').trim()
  return before !== after
}
