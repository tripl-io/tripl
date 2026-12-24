import { afterEach, describe, expect, it } from 'vitest'
import {
  ALL_AMBIENT_GET_KEYS,
  allowUnhandledFetch,
  consumeUnhandledFetches,
  matchAmbientGet,
  recordUnhandledFetch,
  resetUnhandledFetches,
  type AmbientGetKey,
} from './fetchGuard'

const SAMPLE_URLS: Record<AmbientGetKey, string> = {
  'auth-status': '/api/v1/auth/status',
  'row-limits': '/api/v1/orgs/acme/settings/row-limits',
  'ai-status': '/api/v1/projects/demo/ai/status',
  'branch-reviews': '/api/v1/me/branch-reviews?limit=200',
  users: '/api/v1/users?limit=1000&offset=0',
  members: '/api/v1/projects/demo/members',
  'event-type-owners': '/api/v1/projects/demo/event-type-owners',
  branches: '/api/v1/projects/demo/branches',
  'docs-backlinks': '/api/v1/projects/demo/docs/backlinks?kind=event&name=signup',
  dependencies: '/api/v1/projects/demo/dependencies?entity=event%3Aev-1&depth=1',
  subscriptions: '/api/v1/projects/demo/subscriptions/event/ev-1',
  'planned-events': '/api/v1/projects/demo/planned-events?scope_type=event',
  'scans-activity': '/api/v1/projects/demo/scans/activity',
  'implementation-tickets': '/api/v1/projects/demo/events/ev-1/implementation-tickets',
  'health-events': '/api/v1/projects/demo/health/events?ids=ev-1',
  'health-event-types': '/api/v1/projects/demo/health/event-types',
  properties: '/api/v1/projects/demo/properties?offset=0&limit=5000',
  'property-drifts': '/api/v1/projects/demo/properties/property-drifts?event_id=ev-1',
  'variable-drifts': '/api/v1/projects/demo/properties/drifts?event_id=ev-1',
  'anomalies-signals': '/api/v1/projects/demo/anomalies/signals?expanded=true',
  'distribution-drifts': '/api/v1/projects/demo/distribution-drifts?scope_type=event_type',
  seasonality: '/api/v1/projects/demo/scans/scan-1/seasonality?scope_type=event&scope_ref=ev-1',
  'top-movers': '/api/v1/projects/demo/scans/scan-1/top-movers?scope_type=event',
  'alert-inbox': '/api/v1/projects/demo/alert-inbox?status=open&limit=1',
  'anomaly-settings': '/api/v1/projects/demo/anomaly-settings',
  'anomaly-holiday-countries': '/api/v1/projects/demo/anomaly-settings/holiday-countries',
  'anomaly-scope-overrides': '/api/v1/projects/demo/anomaly-settings/scope-overrides',
}

afterEach(() => {
  resetUnhandledFetches()
})

describe('fetchGuard', () => {
  it('records string, URL, and Request unhandled fetches and returns an Error', () => {
    const err = recordUnhandledFetch('/api/v1/missing')
    expect(err.message).toBe('Unhandled fetch: /api/v1/missing')
    recordUnhandledFetch(new URL('https://example.com/api/other'))
    recordUnhandledFetch(new Request('https://example.com/api/req'))

    expect(consumeUnhandledFetches()).toEqual([
      '/api/v1/missing',
      'https://example.com/api/other',
      'https://example.com/api/req',
    ])
    expect(consumeUnhandledFetches()).toEqual([])
  })

  it('suppresses recorded URLs matching allowUnhandledFetch string or RegExp patterns', () => {
    allowUnhandledFetch('/api/expected')
    allowUnhandledFetch(/\/ignored\/\d+/)
    recordUnhandledFetch('/api/expected/one')
    recordUnhandledFetch('/api/ignored/42')
    recordUnhandledFetch('/api/unexpected')

    expect(consumeUnhandledFetches()).toEqual(['/api/unexpected'])
  })

  it('clears allowUnhandledFetch patterns on consume', () => {
    allowUnhandledFetch()
    recordUnhandledFetch('/api/one')
    expect(consumeUnhandledFetches()).toEqual([])

    recordUnhandledFetch('/api/two')
    expect(consumeUnhandledFetches()).toEqual(['/api/two'])
  })

  it('returns HTTP 200 JSON for every registered AmbientGetKey', async () => {
    for (const key of ALL_AMBIENT_GET_KEYS) {
      const response = matchAmbientGet(SAMPLE_URLS[key], [key])
      expect(response, key).not.toBeNull()
      expect(response?.status, key).toBe(200)
      await expect(response?.json()).resolves.not.toBeUndefined()
    }
  })

  it('returns null for disallowed keys, non-GET methods, and non-matching URLs', () => {
    expect(matchAmbientGet('/api/v1/auth/status', ['row-limits'])).toBeNull()
    expect(matchAmbientGet('/api/v1/projects/demo/ai/status', ['ai-status'], { method: 'POST' })).toBeNull()
    expect(
      matchAmbientGet(new Request('http://localhost/api/v1/projects/demo/members', { method: 'DELETE' }), [
        'members',
      ]),
    ).toBeNull()
    expect(matchAmbientGet('/api/v1/projects/demo/ai/status', ['ai-status'], { method: 'PATCH' })).toBeNull()
    expect(matchAmbientGet('/api/v1/projects/demo/impact', ALL_AMBIENT_GET_KEYS, { method: 'POST' })).toBeNull()
    expect(matchAmbientGet('/api/v1/projects/demo/unknown', ALL_AMBIENT_GET_KEYS)).toBeNull()
  })

  it('accepts URL and Request inputs and org-prefixed paths', async () => {
    const fromUrl = matchAmbientGet(new URL('http://localhost/api/v1/orgs/acme/projects/demo/ai/status'), [
      'ai-status',
    ])
    expect(fromUrl?.status).toBe(200)
    await expect(fromUrl?.json()).resolves.toEqual({ enabled: false })

    const fromRequest = matchAmbientGet(
      new Request('http://localhost/api/v1/orgs/acme/projects/demo/subscriptions/event/ev-1'),
      ['subscriptions'],
    )
    expect(fromRequest?.status).toBe(200)
    await expect(fromRequest?.json()).resolves.toEqual({
      entity_type: 'event',
      entity_id: 'ev-1',
      watching: false,
      muted: false,
      reasons: [],
    })
  })
})
