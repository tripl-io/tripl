const unhandledFetches: string[] = []
const allowedPatterns: Array<string | RegExp> = []

function extractUrl(input: string | URL | Request): string {
  if (typeof input === 'string') return input
  if (input instanceof URL) return input.href
  return input.url
}

function extractMethod(input: string | URL | Request, init?: RequestInit): string {
  if (init?.method) return init.method.toUpperCase()
  if (input instanceof Request) return input.method.toUpperCase()
  return 'GET'
}

function parseUrl(raw: string): URL {
  return new URL(raw, 'http://localhost')
}

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

const ORG_PREFIX = '(?:/orgs/[^/]+)?'
const PROJECT_PREFIX = `/api/v1${ORG_PREFIX}/projects/[^/]+`

interface AmbientGetSpec {
  pattern: RegExp
  body: (url: URL) => unknown
}

const AMBIENT_GET_SPECS = {
  'auth-status': {
    pattern: /^\/api\/v1\/auth\/status$/,
    body: () => ({
      has_users: true,
      registration_enabled: true,
      email_configured: false,
      deployment_mode: 'self_hosted',
      email_verification_required: false,
      google_sign_in: false,
      oidc_sign_in: false,
      oidc_button_label: null,
      public_demo: false,
      multi_org: false,
    }),
  },
  'row-limits': {
    pattern: new RegExp(`^/api/v1${ORG_PREFIX}/settings/row-limits$`),
    body: () => ({
      scan_row_limit_default: 50_000,
      metrics_row_limit_default: 50_000,
    }),
  },
  'ai-status': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/ai/status$`),
    body: () => ({ enabled: false }),
  },
  'branch-reviews': {
    pattern: /^\/api\/v1\/me\/branch-reviews$/,
    body: () => ({ items: [], total: 0 }),
  },
  users: {
    pattern: new RegExp(`^/api/v1${ORG_PREFIX}/users$`),
    body: () => [],
  },
  members: {
    pattern: new RegExp(`^${PROJECT_PREFIX}/members$`),
    body: () => [],
  },
  'event-type-owners': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/event-type-owners$`),
    body: () => [],
  },
  branches: {
    pattern: new RegExp(`^${PROJECT_PREFIX}/branches$`),
    body: () => ({ items: [], total: 0 }),
  },
  'docs-backlinks': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/docs/backlinks$`),
    body: (url) => ({
      kind: url.searchParams.get('kind') ?? 'event',
      name: url.searchParams.get('name') ?? '',
      qualifier: url.searchParams.get('qualifier'),
      items: [],
    }),
  },
  dependencies: {
    pattern: new RegExp(`^${PROJECT_PREFIX}/dependencies$`),
    body: (url) => {
      const entity = url.searchParams.get('entity') ?? 'event:'
      const colon = entity.indexOf(':')
      const kind = colon >= 0 ? entity.slice(0, colon) : 'event'
      const id = colon >= 0 ? entity.slice(colon + 1) : ''
      return {
        entity: { kind, id, name: '', exists: true },
        upstream: [],
        downstream: [],
        counts_by_kind: {},
        possible_counts_by_kind: {},
      }
    },
  },
  subscriptions: {
    pattern: new RegExp(`^${PROJECT_PREFIX}/subscriptions/[^/]+/[^/]+$`),
    body: (url) => {
      const parts = url.pathname.split('/')
      const entityId = decodeURIComponent(parts.at(-1) ?? '')
      const entityType = decodeURIComponent(parts.at(-2) ?? 'event')
      return {
        entity_type: entityType,
        entity_id: entityId,
        watching: false,
        muted: false,
        reasons: [],
      }
    },
  },
  'planned-events': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/planned-events$`),
    body: () => [],
  },
  'scans-activity': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/scans/activity$`),
    body: () => ({
      items: [],
      window_from: '2026-01-01T00:00:00Z',
      window_to: '2026-01-02T00:00:00Z',
    }),
  },
  'implementation-tickets': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/events/[^/]+/implementation-tickets$`),
    body: () => [],
  },
  'health-events': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/health/events$`),
    body: () => ({ items: [] }),
  },
  'health-event-types': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/health/event-types$`),
    body: () => ({ items: [] }),
  },
  properties: {
    pattern: new RegExp(`^${PROJECT_PREFIX}/properties$`),
    body: () => ({ items: [], total: 0 }),
  },
  'property-drifts': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/properties/property-drifts$`),
    body: () => ({ items: [], total: 0 }),
  },
  'variable-drifts': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/properties/drifts$`),
    body: () => ({ items: [], total: 0 }),
  },
  'anomalies-signals': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/anomalies/signals$`),
    body: () => [],
  },
  'distribution-drifts': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/distribution-drifts$`),
    body: (url) => ({
      data: [],
      fields: [],
      scope: url.searchParams.get('scope_type') ?? 'event_type',
      event_type_id: null,
      scan_config_id: null,
    }),
  },
  seasonality: {
    pattern: new RegExp(`^${PROJECT_PREFIX}/scans/[^/]+/seasonality$`),
    body: (url) => ({
      cells: [],
      hourly_resolution: true,
      interval: '1h',
      max_count: 0,
      scan_config_id: url.pathname.split('/').at(-2) ?? '',
      scope_ref: url.searchParams.get('scope_ref') ?? '',
      scope_type: url.searchParams.get('scope_type') ?? 'event',
      total_count: 0,
    }),
  },
  'top-movers': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/scans/[^/]+/top-movers$`),
    body: () => [],
  },
  'alert-inbox': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/alert-inbox$`),
    body: () => ({
      items: [],
      total: 0,
      next_cursor: null,
      window_truncated_at: null,
    }),
  },
  'anomaly-settings': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/anomaly-settings$`),
    body: () => ({
      id: null,
      project_id: 'project-1',
      anomaly_detection_enabled: true,
      anomaly_ingestion_settling_minutes: 0,
      baseline_window_buckets: 28,
      detect_event_types: true,
      detect_events: true,
      detect_metrics: true,
      detect_project_total: true,
      holiday_country: null,
      min_expected_count: 10,
      min_history_buckets: 14,
      recent_signal_window_hours: 24,
      sigma_threshold: 3.5,
      created_at: null,
      updated_at: null,
    }),
  },
  'anomaly-holiday-countries': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/anomaly-settings/holiday-countries$`),
    body: () => [],
  },
  'anomaly-scope-overrides': {
    pattern: new RegExp(`^${PROJECT_PREFIX}/anomaly-settings/scope-overrides$`),
    body: () => ({ items: [], total: 0 }),
  },
} satisfies Record<string, AmbientGetSpec>

export type AmbientGetKey = keyof typeof AMBIENT_GET_SPECS

export const ALL_AMBIENT_GET_KEYS = Object.keys(AMBIENT_GET_SPECS) as AmbientGetKey[]

/**
 * Matches a read-only GET request against an explicit per-file allowlist of
 * ambient secondary endpoints fired by shared sub-components. Returns `null`
 * for non-GET methods, unlisted keys, or any non-matching URL so unexpected
 * calls still fail loudly through `recordUnhandledFetch`.
 */
export function matchAmbientGet(
  input: string | URL | Request,
  allowed: readonly AmbientGetKey[],
  init?: RequestInit,
): Response | null {
  if (extractMethod(input, init) !== 'GET') return null
  const url = parseUrl(extractUrl(input))
  for (const key of allowed) {
    const spec = AMBIENT_GET_SPECS[key]
    if (spec.pattern.test(url.pathname)) {
      return jsonResponse(spec.body(url))
    }
  }
  return null
}

/**
 * Records an unexpected fetch URL so `test-setup.ts` fails the test in
 * `afterEach` even when react-query catches the thrown rejection.
 */
export function recordUnhandledFetch(input: string | URL | Request): Error {
  const url = extractUrl(input)
  const allowed = allowedPatterns.some((pattern) =>
    typeof pattern === 'string' ? url.includes(pattern) : pattern.test(url),
  )
  if (!allowed) unhandledFetches.push(url)
  return new Error(`Unhandled fetch: ${url}`)
}

/**
 * Opt out specific URLs (or all URLs when omitted) for tests that deliberately
 * exercise an unhandled-fetch error state. Cleared after every test.
 */
export function allowUnhandledFetch(pattern: string | RegExp = /.*/): void {
  allowedPatterns.push(pattern)
}

export function consumeUnhandledFetches(): string[] {
  const recorded = [...unhandledFetches]
  unhandledFetches.length = 0
  allowedPatterns.length = 0
  return recorded
}

export function resetUnhandledFetches(): void {
  unhandledFetches.length = 0
  allowedPatterns.length = 0
}
