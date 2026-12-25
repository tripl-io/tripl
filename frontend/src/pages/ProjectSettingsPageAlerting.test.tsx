import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, MemoryRouter, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { recordUnhandledFetch } from '@/test/fetchGuard'
import {
  matchProjectFallbackFetch,
  mockJsonResponse,
  projectSettingsRoutes,
} from '@/test/projectSettings.test-helpers'

// CodeMirror needs real layout measurement that jsdom can't provide and
// tokenizes SQL across many spans. Stub it with a plain textarea that exposes
// the value, keeping the suite deterministic and editor content settable.
vi.mock('@uiw/react-codemirror', () => ({
  default: ({
    value,
    onChange,
    placeholder,
  }: {
    value: string
    onChange: (v: string) => void
    placeholder?: string
  }) => (
    <textarea
      value={value}
      onChange={e => onChange(e.target.value)}
      placeholder={placeholder}
    />
  ),
}))

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ProjectSettingsPage — alerting', () => {
  it('renders alert destinations on the alerting tab', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/alert-destinations')) {
        return mockJsonResponse([
          {
            id: 'dest-1',
            project_id: 'project-1',
            type: 'slack',
            name: 'Main Slack',
            enabled: true,
            webhook_set: true,
            bot_token_set: false,
            chat_id: null,
            delivery_count: 0,
            incident_count: 0,
            rules: [],
            created_at: '2026-04-11T00:00:00Z',
            updated_at: '2026-04-11T00:00:00Z',
          },
          {
            id: 'dest-2',
            project_id: 'project-1',
            type: 'telegram',
            name: 'Ops Bot',
            enabled: false,
            webhook_set: false,
            bot_token_set: true,
            chat_id: '-100123',
            delivery_count: 0,
            incident_count: 0,
            rules: [],
            created_at: '2026-04-11T00:00:00Z',
            updated_at: '2026-04-11T00:00:00Z',
          },
        ])
      }
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events?')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/alert-deliveries')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/monitors-summary')) return mockJsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=destinations']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // Wait generously for the alerting tab's several concurrent queries to
    // settle under full-suite load (this assertion was the flaky one).
    expect(await screen.findByText('Main Slack', undefined, { timeout: 5000 })).toBeInTheDocument()
    expect(await screen.findByText('Ops Bot')).toBeInTheDocument()
    expect(await screen.findByText('chat -100123')).toBeInTheDocument()
  })

  it('prefills a new alert rule with the default template and list property help', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/alert-destinations')) {
        return mockJsonResponse([{
          id: 'dest-1',
          project_id: 'project-1',
          type: 'telegram',
          name: 'Ops Bot',
          enabled: true,
          webhook_set: false,
          bot_token_set: true,
          chat_id: '-100123',
          delivery_count: 0,
          incident_count: 0,
          rules: [],
          created_at: '2026-04-11T00:00:00Z',
          updated_at: '2026-04-11T00:00:00Z',
        }])
      }
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events?')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/alert-deliveries')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/monitors-summary')) return mockJsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=monitors']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // The rule form moved to the Monitors section with the rules.
    fireEvent.click(await screen.findByRole('button', { name: /New rule/ }))

    const dialog = await screen.findByRole('dialog')
    // The templates are collapsed by default.
    fireEvent.click(within(dialog).getByRole('button', { name: /Customize message/ }))
    const templateField = within(dialog)
      .getAllByRole('combobox')
      .find(element => element instanceof HTMLTextAreaElement)

    expect(templateField).toBeDefined()
    expect(templateField).toHaveValue(
      '[tripl · ${project_name}] ${matched_count} alerts\n\n'
      + '${items_text}\n\n'
      + 'Rule: ${rule_name} · Scan: ${scan_name} · Sent to ${channel}: ${destination_name}'
      + '${footer_line}',
    )
    expect(dialog.textContent).toContain('Use')
    expect(dialog.textContent).toContain('${items_text}')
    expect(dialog.textContent).toContain('full matched alert list')
  })

  it('starts the alerting tab fresh when the project changes', async () => {
    // the route element is reused across `:slug`, so an open rule
    // dialog (and filters, drafts) from project A carried into project B.
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const match = /\/api\/v1\/projects\/(demo|other)\/(.*)$/.exec(url)
      const rest = match?.[2] ?? ''
      if (rest === 'alert-destinations') {
        return mockJsonResponse([{
          id: `dest-${match?.[1]}`,
          project_id: 'project-1',
          type: 'telegram',
          name: 'Ops Bot',
          enabled: true,
          webhook_set: false,
          bot_token_set: true,
          chat_id: '-100123',
          delivery_count: 0,
          incident_count: 0,
          rules: [],
          created_at: '2026-04-11T00:00:00Z',
          updated_at: '2026-04-11T00:00:00Z',
        }])
      }
      if (rest === 'event-types') return mockJsonResponse([])
      if (rest.startsWith('events?')) return mockJsonResponse({ items: [], total: 0 })
      if (rest === 'scans') return mockJsonResponse([])
      if (rest.startsWith('alert-deliveries')) return mockJsonResponse({ items: [], total: 0 })
      if (rest === 'monitors-summary') return mockJsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=monitors']}>
          <Link to="/p/other/alerting?section=monitors">Switch project</Link>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: /New rule/ }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()

    // A link outside the dialog: the modal marks the rest of the page inert
    // for pointer users, but the navigation is what is under test here.
    fireEvent.click(screen.getByText('Switch project'))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(await screen.findByRole('button', { name: /New rule/ })).toBeInTheDocument()
  })

  it('renders alert rule summary on the alerting tab', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/alert-destinations')) {
        return mockJsonResponse([{
          id: 'dest-1',
          project_id: 'project-1',
          type: 'slack',
          name: 'Main Slack',
          enabled: true,
          webhook_set: true,
          bot_token_set: false,
          chat_id: null,
          delivery_count: 0,
          incident_count: 0,
          rules: [{
            id: 'rule-1',
            destination_id: 'dest-1',
            name: 'Main Rule',
            enabled: true,
            muted: false,
            muted_until: null,
            total_deliveries: 0,
            incident_count: 0,
            last_delivery_at: null,
            last_delivery_status: null,
            include_project_total: true,
            include_event_types: true,
            include_events: true,
            include_schema_drifts: false,
            confirm_hourly_anomalies: false,
            notify_on_spike: true,
            notify_on_drop: false,
            min_percent_delta: 15,
            min_absolute_delta: 5,
            min_expected_count: 10,
            cooldown_minutes: 1440,
            message_template: '*${scope_name}* ${actual_count}/${expected_count}',
            message_format: 'slack_mrkdwn',
            filters: [
              { id: 'filter-1', field: 'event_type', operator: 'not_in', values: ['type-1'] },
              { id: 'filter-2', field: 'event', operator: 'not_in', values: ['event-1'] },
            ],
            created_at: '2026-04-11T00:00:00Z',
            updated_at: '2026-04-11T00:00:00Z',
          }],
          created_at: '2026-04-11T00:00:00Z',
          updated_at: '2026-04-11T00:00:00Z',
        }])
      }
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events?')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/alert-deliveries')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/monitors-summary')) return mockJsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=monitors']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('link', { name: 'Main Rule' })).toBeInTheDocument()
    // Each setting is a labelled pair, not one run-on line —
    // now behind the row's expansion, since the list leads with state.
    fireEvent.click(screen.getByRole('button', { name: 'Show settings for Main Rule' }))
    expect(screen.getByText('total, groups, events')).toBeInTheDocument()
    expect(screen.getByText('up')).toBeInTheDocument()
    expect(screen.getByText('1d')).toBeInTheDocument()
    expect(screen.getByText('custom (slack_mrkdwn)')).toBeInTheDocument()
  })

  it('does not collapse into setup when an audit filter matches nothing', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)

      // A project whose destinations were deleted but whose delivery history
      // remains — the only shape where this can bite.
      if (url.endsWith('/api/v1/projects/demo/alert-destinations')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events?')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/alert-inbox')) return mockJsonResponse({ items: [], total: 0 })
      // The unfiltered probe (limit=1) says deliveries exist; the filtered audit
      // list says this filter matches none. Reading the gate off the FILTERED
      // one replaced the page with the setup checklist — taking the filter bar
      // that caused it along, so there was nothing left to undo.
      if (url.includes('/alert-deliveries')) {
        return url.includes('limit=1')
          ? mockJsonResponse({ items: [], total: 3 })
          : mockJsonResponse({ items: [], total: 0 })
      }
      if (url.endsWith('/api/v1/projects/demo')) {
        return mockJsonResponse({ id: 'project-1', slug: 'demo', name: 'Demo' })
      }
      return mockJsonResponse({})
    })

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=audit&status=failed']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // Still the real page: tabs present, and the Audit filter bar still there to
    // undo the filter with.
    expect(await screen.findByRole('tab', { name: 'Delivery log' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    // The log panel is its own chunk, so it can land a tick
    // after the tab strip.
    expect(await screen.findByRole('combobox', { name: /^Status filter/ })).toBeInTheDocument()
    expect(screen.queryByText('Set up alerting')).toBeNull()
  })

  it('lands an alert deep link on the Inbox, not on the configuration tab', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/alert-destinations')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events?')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/alert-inbox')) return mockJsonResponse({ items: [], total: 0 })
      // Non-zero so the page is past guided setup and the tab strip exists.
      if (url.includes('/alert-deliveries')) return mockJsonResponse({ items: [], total: 3 })
      if (url.endsWith('/api/v1/projects/demo')) {
        return mockJsonResponse({ id: 'project-1', slug: 'demo', name: 'Demo' })
      }
      return mockJsonResponse({})
    })

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        {/* The shape an alert message carries: delivery id in the path, the
            quoted row in `?item=`, the incident in `?incident=`. No `?section=`,
            because the backend does not emit one — the page has to infer it. */}
        <MemoryRouter
          initialEntries={[
            '/p/demo/alerting/delivery-1?item=event%3Aevent-1&incident=group-1',
          ]}
        >
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    // Inbox is where the incident can be acted on; landing on Destinations
    // would put the reader one click from the thing the alert was about.
    expect(await screen.findByRole('tab', { name: 'Inbox' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    for (const name of ['Rules', 'Destinations', 'Delivery log']) {
      expect(screen.getByRole('tab', { name })).toHaveAttribute('aria-selected', 'false')
    }
  })

  it('expands alert delivery audit items', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)

      if (url.endsWith('/api/v1/projects/demo/alert-destinations')) return mockJsonResponse([])
      if (url.endsWith('/api/v1/projects/demo/event-types')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/events?')) return mockJsonResponse({ items: [], total: 0 })
      if (url.endsWith('/api/v1/projects/demo/scans')) return mockJsonResponse([])
      if (url.includes('/api/v1/projects/demo/alert-deliveries/delivery-1')) {
        return mockJsonResponse({
          id: 'delivery-1',
          project_id: 'project-1',
          scan_config_id: 'scan-1',
          scan_job_id: null,
          destination_id: 'dest-1',
          rule_id: 'rule-1',
          destination_name: 'Main Slack',
          rule_name: 'Main Rule',
          scan_name: 'Main Scan',
          status: 'sent',
          channel: 'slack',
          matched_count: 1,
          payload_snapshot: { items: [{}] },
          error_message: null,
          created_at: '2026-04-11T00:00:00Z',
          updated_at: '2026-04-11T00:00:00Z',
          sent_at: '2026-04-11T00:01:00Z',
          items: [{
            id: 'item-1',
            delivery_id: 'delivery-1',
            scope_type: 'event',
            scope_ref: 'event-1',
            scope_name: 'purchase:success',
            event_type_id: null,
            event_id: null,
            bucket: '2026-04-11T00:00:00Z',
            direction: 'drop',
            actual_count: 10,
            expected_count: 20,
            absolute_delta: 10,
            percent_delta: 50,
            details_path: 'http://localhost:5173/p/demo/events/detail/event-1',
            monitoring_path: 'http://localhost:5173/p/demo/monitoring/event/event-1',
          }],
        })
      }
      if (url.includes('/api/v1/projects/demo/alert-deliveries')) {
        return mockJsonResponse({
          items: [{
            id: 'delivery-1',
            project_id: 'project-1',
            scan_config_id: 'scan-1',
            scan_job_id: null,
            destination_id: 'dest-1',
            rule_id: 'rule-1',
            destination_name: 'Main Slack',
            rule_name: 'Main Rule',
            scan_name: 'Main Scan',
            status: 'sent',
            channel: 'slack',
            matched_count: 1,
            payload_snapshot: { preview: 'one alert' },
            error_message: null,
            created_at: '2026-04-11T00:00:00Z',
            updated_at: '2026-04-11T00:00:00Z',
            sent_at: '2026-04-11T00:01:00Z',
          }],
          total: 1,
        })
      }

      const fallback = matchProjectFallbackFetch(input, init)
      if (fallback) return fallback
      throw recordUnhandledFetch(url)
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=audit']}>
          <Routes>
            {projectSettingsRoutes()}
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    const row = await screen.findByText('Main Slack')
    fireEvent.click(within(row.closest('tr')!).getByRole('button'))

    expect(await screen.findByText('purchase:success')).toBeInTheDocument()
    expect(screen.getByText('details')).toBeInTheDocument()
    expect(screen.getByText('50.0%')).toBeInTheDocument()
  })
})
