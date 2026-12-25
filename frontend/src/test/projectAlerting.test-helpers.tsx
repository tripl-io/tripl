import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'

import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import ProjectAlertingTab from '@/pages/ProjectAlertingTab'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import type { Persona } from '@/test/persona'
import { PersonaProject } from '@/test/PersonaProject'
import type { AlertDelivery, AlertDestination, AlertInboxGroup, AlertRule, Role } from '@/types'

/** The Inbox's status facet is a FilterSelect chip now, not toggle buttons. */
export async function pickInboxStatus(label: string) {
  fireEvent.click(screen.getByRole('combobox', { name: /^Status filter/ }))
  fireEvent.click(await screen.findByRole('option', { name: label }))
}

export function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

export function makeRule(overrides: Partial<AlertRule> = {}): AlertRule {
  return {
    id: 'rule-1',
    destination_id: 'dest-1',
    name: 'payment_failed spike',
    enabled: true,
    include_project_total: true,
    include_event_types: true,
    include_events: false,
    include_schema_drifts: false,
    include_distribution_drifts: false,
    include_release_regressions: false,
    include_variable_value_drifts: false,
    include_metrics: false,
    include_source_freshness: false,
    confirm_hourly_anomalies: false,
    notify_on_spike: true,
    notify_on_drop: false,
    ai_explanation_enabled: false,
    min_percent_delta: 50,
    min_absolute_delta: 0,
    min_expected_count: 100,
    cooldown_minutes: 60,
    message_template: null,
    items_template: null,
    message_format: 'plain',
    filters: [],
    include_lifecycle: false,
    include_property_drifts: false,
    notify_owners: false,
    scan_config_id: null,
    muted: false,
    muted_until: null,
    total_deliveries: 0,
    incident_count: 0,
    last_delivery_at: null,
    last_delivery_status: null,
    created_at: '2026-06-13T10:00:00Z',
    updated_at: '2026-06-13T10:00:00Z',
    ...overrides,
  }
}

export function makeDestination(overrides: Partial<AlertDestination> = {}): AlertDestination {
  return {
    id: 'dest-1',
    project_id: 'proj-1',
    type: 'slack',
    name: 'Main Slack',
    enabled: true,
    webhook_set: true,
    bot_token_set: false,
    chat_id: null,
    target_url_set: false,
    webhook_header_name: null,
    email_recipients: null,
    email_from_address: null,
    email_subject_template: null,
    jira_base_url: null,
    jira_auth_email: null,
    jira_api_token_set: false,
    jira_project_key: null,
    jira_issue_type: null,
    linear_api_key_set: false,
    linear_team_id: null,
    linear_state_id: null,
    linear_label_ids: null,
    pagerduty_routing_key_set: false,
    pagerduty_severity: null,
    teams_webhook_set: false,
    is_local: false,
    held_count: 0,
    project_timezone: 'UTC',
    weekly_digest_enabled: true,
    plan_changes_enabled: false,
    delivery_schedule_cron: null,
    last_digest_at: null,
    next_digest_at: null,
    delivery_count: 0,
    incident_count: 0,
    rules: [],
    created_at: '2026-06-13T10:00:00Z',
    updated_at: '2026-06-13T10:00:00Z',
    ...overrides,
  }
}

export function makeInboxGroup(overrides: Partial<AlertInboxGroup> = {}): AlertInboxGroup {
  return {
    correlation_group_id: 'grp-1',
    status: 'open',
    muted: false,
    muted_until: null,
    note: null,
    false_positive_count: 0,
    item_count: 1,
    delivery_count: 1,
    latest_bucket: '2026-06-13T10:00:00Z',
    first_delivery_at: '2026-06-13T09:00:00Z',
    latest_delivery_at: '2026-06-13T10:05:00Z',
    direction: 'spike',
    actual_count: 1500,
    expected_count: 1010,
    percent_delta: 48.5,
    max_abs_percent_delta: null,
    scope_type: 'event',
    scope_types: ['event'],
    scope_ref: 'scope-1',
    event_id: null,
    scope_names: ['payment_failed'],
    destination_names: ['Main Slack'],
    rules: [{ id: 'rule-1', name: 'payment_failed spike' }],
    rule_names: ['payment_failed spike'],
    scan_names: ['prod events'],
    acted_at: null,
    acted_by: null,
    acted_by_name: null,
    owners: [],
    reopen_reason: null,
    reopened_at: null,
    ...overrides,
  }
}

export function makeDelivery(overrides: Partial<AlertDelivery> = {}): AlertDelivery {
  return {
    id: 'del-1',
    project_id: 'proj-1',
    scan_config_id: 'scan-1',
    scan_job_id: null,
    destination_id: 'dest-1',
    rule_id: 'rule-1',
    destination_name: 'Main Slack',
    rule_name: 'payment_failed spike',
    scan_name: 'prod events',
    status: 'sent',
    channel: 'slack',
    matched_count: 1,
    payload_snapshot: null,
    error_message: null,
    is_local: false,
    is_simulated: false,
    created_at: '2026-06-13T10:05:00Z',
    updated_at: '2026-06-13T10:05:00Z',
    sent_at: '2026-06-13T10:05:00Z',
    ...overrides,
  }
}

// Empty-state payloads for every endpoint the tab (and RoutingRulesPanel) hits,
// so the component renders without firing real network requests. Pass
// `destinations` to exercise the populated / partially-configured layouts, and
// `inbox` / `deliveries` when a test cares what the Inbox and Audit panels count.
export function mockAlertingFetch(
  destinations: unknown[] = [],
  {
    isDemo = false,
    inbox = [] as unknown[],
    deliveries = [] as unknown[],
    // Null is the ordinary answer — the server reached back the whole 30 days.
    // A string is the shortened window it reports when its row cap bit first.
    windowTruncatedAt = null as string | null,
    // Left out of the project body unless given, as in the fixtures written
    // before guided setup read it; a number adds `summary.scan_count`.
    scanCount = undefined as number | undefined,
  } = {},
) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    // The tab reads the project to know whether it is a zero-egress demo.
    if (/\/projects\/[^/]+$/.test(url)) {
      return jsonResponse({
        id: 'proj-1',
        slug: 'demo',
        name: 'Demo',
        is_demo: isDemo,
        ...(scanCount === undefined ? {} : { summary: { scan_count: scanCount } }),
      })
    }
    if (url.includes('/alert-destinations')) return jsonResponse(destinations)
    if (url.includes('/alert-deliveries')) {
      return jsonResponse({ items: deliveries, total: deliveries.length })
    }
    // The list, not the per-group route below it: a deep-linked incident is
    // fetched by id and would otherwise be answered with a list body.
    if (/\/alert-inbox(\?|$)/.test(url)) {
      return jsonResponse({
        items: inbox,
        total: inbox.length,
        window_truncated_at: windowTruncatedAt,
      })
    }
    if (url.includes('/monitors-summary')) {
      return jsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })
    }
    if (url.includes('/event-types')) return jsonResponse([])
    if (url.includes('/events')) return jsonResponse({ items: [], total: 0 })
    if (url.includes('/scans')) return jsonResponse([])
    const ambient = matchAmbientGet(input, ['ai-status', 'anomaly-settings', 'members', 'users'], init)
    if (ambient) return ambient
    throw recordUnhandledFetch(url)
  })
}

/**
 * The page is three tabs now, so a test has to say which one it is looking at.
 * No argument means no `?section=`, i.e. exactly what a bare link does — which
 * is what the guided-setup tests want to exercise.
 */
export function renderTab(
  section?: 'inbox' | 'monitors' | 'destinations' | 'audit',
  role: Persona = 'member',
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const path = `/p/demo/alerting${section ? `?section=${section}` : ''}`
  return render(
    <AuthContext.Provider value={authValue(role === 'viewer' ? 'member' : role)}>
      <PersonaProject persona={role}>
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={[path]}>
            <ProjectAlertingTab slug="demo" />
          </MemoryRouter>
        </QueryClientProvider>
      </PersonaProject>
    </AuthContext.Provider>,
  )
}

/**
 * A session at one role.
 *
 * Every write on this page is editor-only server-side, and the page had no
 * concept of a role at all — the string "viewer" appeared nowhere in the
 * frontend, so a viewer was shown ~80 fully enabled controls, each of which
 * answered 403.
 */
export function authValue(role: Role): AuthContextValue {
  return {
    user: {
      id: 'user-1',
      email: 'someone@example.com',
      name: 'Someone',
      role,
      is_platform_admin: false,
      orgs: [],
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    },
    status: 'authenticated',
    error: null,
    isLoggingOut: false,
    logout: async () => {},
    refresh: () => {},
  }
}

/** Radix opens a dropdown on pointerdown (or a key), not on click. */
export async function openAddDestinationMenu() {
  const trigger = await screen.findByRole('button', { name: /New destination/ })
  fireEvent.keyDown(trigger, { key: 'Enter' })
}

/** The manual channel picker sits behind one link on a project with a scan. */
export async function openManualSetup() {
  fireEvent.click(await screen.findByRole('button', { name: 'Set it up manually' }))
}
