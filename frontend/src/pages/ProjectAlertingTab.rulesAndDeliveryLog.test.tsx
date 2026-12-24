import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { alertDeliveriesKey } from '@/lib/queryKeys'
import { at } from '@/test/at'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  jsonResponse,
  makeDelivery,
  makeDestination,
  makeInboxGroup,
  makeRule,
  mockAlertingFetch,
  renderTab,
} from '@/test/projectAlerting.test-helpers'
import type { AlertRule } from '@/types'

import ProjectAlertingTab from './ProjectAlertingTab'
import { failedWindowFrom } from './alerting/deliveryFilters'

// The sections are lazy chunks. Load them once up front, so no
// test's first wait also pays for transforming a section's module graph.
beforeAll(async () => {
  await Promise.all([
    import('./alerting/MonitorsSection'),
    import('./alerting/DestinationsSection'),
    import('./alerting/AlertingInbox'),
    import('./alerting/InboxBulkActionBar'),
    import('./alerting/AlertAuditPanel'),
  ])
}, 30_000)

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
  Toaster: () => null,
}))

const tabCounts = vi.hoisted(() => ({
  value: { openIncidents: undefined as number | undefined, failedDeliveries: undefined as number | undefined },
}))
vi.mock('./alerting/useAlertingTabCounts', () => ({
  useAlertingTabCounts: () => tabCounts.value,
}))

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ProjectAlertingTab — catalog metric scope', () => {
  // Detection has always scored catalog metrics, but include_metrics had no box
  // on the rule form, so a metric-scope signal could not be routed anywhere.
  function mockWithRulePatches(rule: AlertRule) {
    const patches: Record<string, unknown>[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (/\/rules\//.test(url) && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patches.push(body)
        return jsonResponse({ ...rule, ...body })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [rule] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/alert-inbox')) return jsonResponse({ items: [], total: 0 })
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
    return patches
  }

  it('seeds the Metrics box from the saved rule', async () => {
    mockWithRulePatches(makeRule({ include_metrics: true }))
    // The rule form moved to the Monitors section with the rules.
    renderTab('monitors')

    fireEvent.click(await screen.findByRole('button', { name: /Edit rule/ }))

    expect(await screen.findByLabelText('Metrics')).toBeChecked()
  })

  it('sends include_metrics when the box is ticked', async () => {
    const patches = mockWithRulePatches(makeRule({ include_metrics: false }))
    renderTab('monitors')

    fireEvent.click(await screen.findByRole('button', { name: /Edit rule/ }))
    fireEvent.click(await screen.findByLabelText('Metrics'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(patches).toHaveLength(1))
    expect(at(patches, 0).include_metrics).toBe(true)
    // The neighbouring scopes ride along unchanged rather than being reset.
    expect(at(patches, 0).include_events).toBe(false)
  })
})

describe('ProjectAlertingTab — narrowing a rule to one scan', () => {
  // A rule hangs off a destination and a destination off a project, so a rule
  // used to fire for every scan there is, with no filter able to say otherwise.
  // `scan_config_id` is that missing control; null keeps the old behaviour.
  const SCANS = [
    { id: 'scan-ios', name: 'Old events (iOS)' },
    { id: 'scan-web', name: 'Web' },
  ]

  function mockWithScans(rule: AlertRule) {
    const patches: Record<string, unknown>[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (/\/rules\//.test(url) && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        patches.push(body)
        return jsonResponse({ ...rule, ...body })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [rule] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/alert-inbox')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/monitors-summary')) {
        return jsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })
      }
      if (url.includes('/event-types')) return jsonResponse([])
      if (url.includes('/events')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/scans')) return jsonResponse(SCANS)
      const ambient = matchAmbientGet(input, ['ai-status', 'anomaly-settings', 'members', 'users'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    return patches
  }

  it('names the bound scan in the rule settings, and says "all scans" when unbound', async () => {
    // Label and value are separate nodes since the run-on settings line was
    // split into labelled pairs, so the scan is asserted by its
    // value under the "Scan" label rather than as one "Scan: …" string. The
    // pairs now sit behind the row's expansion — the list is for
    // scanning state, the settings are one click under it.
    mockWithScans(makeRule({ scan_config_id: 'scan-ios' }))
    const { unmount } = renderTab('monitors')
    fireEvent.click(await screen.findByRole('button', { name: /Show settings for/ }))
    expect(await screen.findByText('Old events (iOS)')).toBeInTheDocument()
    unmount()

    vi.restoreAllMocks()
    mockWithScans(makeRule({ scan_config_id: null }))
    renderTab('monitors')
    fireEvent.click(await screen.findByRole('button', { name: /Show settings for/ }))
    expect(await screen.findByText('all scans')).toBeInTheDocument()
  })

  it('seeds the Scan picker from the saved rule', async () => {
    mockWithScans(makeRule({ scan_config_id: 'scan-web' }))
    renderTab('monitors')

    fireEvent.click(await screen.findByRole('button', { name: /Edit rule/ }))

    expect(await screen.findByRole('combobox', { name: 'Scan' })).toHaveTextContent('Web')
  })

  it('carries the saved scan binding through an unrelated edit', async () => {
    // The binding must survive a save that never touched it — otherwise editing
    // any other field would silently widen the rule back to the whole project.
    const patches = mockWithScans(makeRule({ scan_config_id: 'scan-ios', include_metrics: false }))
    renderTab('monitors')

    fireEvent.click(await screen.findByRole('button', { name: /Edit rule/ }))
    fireEvent.click(await screen.findByLabelText('Metrics'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(patches).toHaveLength(1))
    expect(at(patches, 0).scan_config_id).toBe('scan-ios')
  })

  it('sends an explicit null for a rule that watches every scan', async () => {
    // Omitting the key would leave a previously bound rule bound: the API
    // distinguishes "not mentioned" from "widen me back to the project".
    const patches = mockWithScans(makeRule({ scan_config_id: null }))
    renderTab('monitors')

    fireEvent.click(await screen.findByRole('button', { name: /Edit rule/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(patches).toHaveLength(1))
    expect(patches[0]).toHaveProperty('scan_config_id', null)
  })
})

describe('ProjectAlertingTab — per-scan focus via ?scan=', () => {
  // A scan run's "Alerts queued" counter links here with `?scan=<id>`. Without
  // the seed the link lands on an unfiltered audit log — which does not close
  // the finding: the owner still cannot get from a Telegram message back to the
  // scan that produced it.
  function mockWithDeliveryUrls(scans: unknown[]) {
    const deliveryUrls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-deliveries')) {
        deliveryUrls.push(url)
        return jsonResponse({ items: [], total: 0 })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-inbox')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/monitors-summary')) {
        return jsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })
      }
      if (url.includes('/event-types')) return jsonResponse([])
      if (url.includes('/events')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/scans')) return jsonResponse(scans)
      const ambient = matchAmbientGet(input, ['ai-status', 'anomaly-settings', 'members', 'users'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    return deliveryUrls
  }

  function renderWithFocus(focusScanId?: string) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting']}>
          <ProjectAlertingTab slug="demo" focusScanId={focusScanId} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it('seeds the delivery scan filter, so the audit log opens already narrowed', async () => {
    // A real scan id: a malformed `?scan=` is dropped before any request.
    const scanId = '5c0a1d2e-0000-4000-8000-000000000001'
    const deliveryUrls = mockWithDeliveryUrls([{ id: scanId, name: 'Snowplow Events (iOS)' }])
    renderWithFocus(scanId)

    // Every request for the audit LIST carries the scan — not just eventually,
    // but from the first one, so no unfiltered page is ever shown.
    //
    // The `limit=1` probe is excluded on purpose: it asks "has this project ever
    // delivered", which decides whether the page collapses into guided setup,
    // and it must stay filter-free — reading that gate off the filtered query is
    // what let an audit filter matching nothing replace the page with the setup
    // checklist, taking the filter bar with it.
    await waitFor(() => expect(deliveryUrls.length).toBeGreaterThan(0))
    const listUrls = deliveryUrls.filter(url => !url.includes('limit=1'))
    expect(listUrls.length).toBeGreaterThan(0)
    for (const url of listUrls) {
      expect(url).toContain(`scan_config_id=${scanId}`)
    }
  })

  it('asks for nothing scan-specific when no ?scan= was given', async () => {
    const deliveryUrls = mockWithDeliveryUrls([{ id: 'scan-1', name: 'Snowplow Events (iOS)' }])
    renderWithFocus(undefined)

    await waitFor(() => expect(deliveryUrls.length).toBeGreaterThan(0))
    for (const url of deliveryUrls) {
      expect(url).not.toContain('scan_config_id')
    }
  })

  it('degrades an unknown ?scan= to All once the scan list resolves', async () => {
    // A deleted scan or a stale link must not pin the audit log to a filter that
    // can never match, leaving a permanently empty page with no explanation.
    const deliveryUrls = mockWithDeliveryUrls([{ id: 'scan-1', name: 'Snowplow Events (iOS)' }])
    renderWithFocus('scan-that-was-deleted')

    // The first request may still carry the id (the scan list is in flight and
    // dropping a filter on a `[]` default would discard VALID ones); what must
    // not survive is the settled state.
    // By role: the tab and the panel it opens now share this label.
    await screen.findByRole('tab', { name: 'Delivery log' })
    await waitFor(() => {
      expect(deliveryUrls.length).toBeGreaterThan(0)
      expect(deliveryUrls.at(-1)).not.toContain('scan_config_id')
    })
  })
  it('does not claim a filter is active when the unknown ?scan= was dropped', async () => {
    const deliveryUrls = mockWithDeliveryUrls([{ id: 'scan-1', name: 'Snowplow Events (iOS)' }])
    renderWithFocus('scan-that-was-deleted')

    await screen.findByRole('tab', { name: 'Delivery log' })
    await waitFor(() => expect(deliveryUrls.at(-1)).not.toContain('scan_config_id'))
    // Nothing is filtering, so "0 deliveries match the filter" and a Clear
    // button over it would describe a filter the request is not applying.
    expect(screen.queryByText(/match(es)? the filter/)).toBeNull()
    expect(screen.queryByRole('button', { name: /Clear filters/ })).toBeNull()
    expect(screen.getByText('No deliveries yet.')).toBeInTheDocument()
  })
})

// The Inbox moved its filters to the URL so a filtered view survives Back and
// can be shared; the Delivery log kept status, channel, destination, rule,
// dates and the page in component state, so opening a scope link from a
// delivery and pressing Back lost all of them.
describe('ProjectAlertingTab — the delivery log remembers where it was', () => {
  afterEach(() => {
    tabCounts.value = { openIncidents: undefined, failedDeliveries: undefined }
  })

  function mockDeliveryLog() {
    const deliveryUrls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-deliveries')) {
        deliveryUrls.push(url)
        return jsonResponse({ items: [makeDelivery()], total: 120 })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (/\/alert-inbox(\?|$)/.test(url)) return jsonResponse({ items: [], total: 0 })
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
    return deliveryUrls
  }

  function LocationProbe() {
    const location = useLocation()
    return <div>delivery-location:{location.search}</div>
  }

  function renderLog(entry: string) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[entry]}>
          <LocationProbe />
          <ProjectAlertingTab slug="demo" />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    return queryClient
  }

  it('captions a revisited page by its own rows after its refresh failed', async () => {
    mockDeliveryLog()
    const served = vi.mocked(globalThis.fetch).getMockImplementation()!
    let down = false
    vi.mocked(globalThis.fetch).mockImplementation(async (input, init) =>
      down && String(input).includes('offset=50')
        ? new Response(JSON.stringify({ detail: 'Bad gateway' }), { status: 502 })
        : served(input, init))
    const queryClient = renderLog('/p/demo/alerting?section=audit&delivery_offset=50')
    await screen.findByText('Showing 51–51 of 120 deliveries.')

    down = true
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: alertDeliveriesKey('demo') })
    })
    fireEvent.click(screen.getByRole('button', { name: 'Newer' }))
    await screen.findByText(/^Showing the most recent 1 of 120/)
    fireEvent.click(screen.getByRole('button', { name: 'Older' }))

    expect(await screen.findByText('Showing 51–51 of 120 deliveries.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Newer' })).toBeEnabled()
  })

  it('reads the filters and the page back out of the URL', async () => {
    const deliveryUrls = mockDeliveryLog()
    renderLog(
      '/p/demo/alerting?section=audit&delivery_status=failed&delivery_channel=slack&delivery_offset=50',
    )

    await waitFor(() => {
      const listUrls = deliveryUrls.filter(url => !url.includes('limit=1&') && !url.endsWith('limit=1'))
      expect(listUrls.length).toBeGreaterThan(0)
      expect(listUrls.at(-1)).toContain('status=failed')
      expect(listUrls.at(-1)).toContain('channel=slack')
      expect(listUrls.at(-1)).toContain('offset=50')
    })
    expect(await screen.findByText('Showing 51–51 of 120 deliveries.')).toBeInTheDocument()
  })

  it('opens the delivery log for the name the tab shows, ?section=deliveries', async () => {
    const deliveryUrls = mockDeliveryLog()
    renderLog('/p/demo/alerting?section=deliveries')

    await waitFor(() => expect(deliveryUrls.some(url => url.includes('limit=50'))).toBe(true))
    expect(screen.getByRole('tab', { name: /Delivery log/ })).toHaveAttribute('aria-selected', 'true')
  })

  it('drops a status the log does not know rather than sending it', async () => {
    const deliveryUrls = mockDeliveryLog()
    renderLog('/p/demo/alerting?section=audit&delivery_status=bogus')

    await waitFor(() => expect(deliveryUrls.some(url => url.includes('limit=50'))).toBe(true))
    for (const url of deliveryUrls) expect(url).not.toContain('status=')
  })

  it('drops malformed ids rather than sending a request the API would 422', async () => {
    const deliveryUrls = mockDeliveryLog()
    renderLog(
      '/p/demo/alerting?section=audit&delivery_destination=bogus&delivery_rule=0b1c2d3e-4f5a',
    )

    await waitFor(() => expect(deliveryUrls.some(url => url.includes('limit=50'))).toBe(true))
    for (const url of deliveryUrls) {
      expect(url).not.toContain('destination_id=')
      expect(url).not.toContain('rule_id=')
    }
  })

  it('still sends a well-formed destination id from the URL', async () => {
    const deliveryUrls = mockDeliveryLog()
    const id = '3f2a9c1e-8b7d-4e6f-9a0b-1c2d3e4f5a6b'
    renderLog(`/p/demo/alerting?section=audit&delivery_destination=${id}`)

    await waitFor(() => {
      expect(deliveryUrls.some(url => url.includes(`destination_id=${id}`))).toBe(true)
    })
  })

  it('writes a filter change to the URL and restarts at the first page', async () => {
    mockDeliveryLog()
    renderLog('/p/demo/alerting?section=audit&delivery_offset=50')

    fireEvent.click(await screen.findByRole('combobox', { name: /^Status filter/ }))
    fireEvent.click(await screen.findByRole('option', { name: 'Failed' }))

    const probe = await screen.findByText(/delivery-location:.*delivery_status=failed/)
    expect(probe.textContent).toContain('section=audit')
    expect(probe.textContent).not.toContain('delivery_offset')
  })

  it('offers "Show N failed" until a status filter is set, and applies status with the 30-day bound', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 11, 21, 15, 30))
    try {
      tabCounts.value = { openIncidents: undefined, failedDeliveries: 4 }
      const deliveryUrls = mockDeliveryLog()
      renderLog('/p/demo/alerting?section=audit&delivery_channel=slack&delivery_to=2026-12-01')

      fireEvent.click(await screen.findByRole('button', { name: 'Show 4 failed' }))

      const probe = await screen.findByText(/delivery-location:.*delivery_status=failed/)
      expect(probe.textContent).toContain('delivery_from=2026-11-21')
      // The list must be what the pill counted: other filters are replaced, not merged.
      expect(probe.textContent).not.toContain('delivery_channel')
      expect(probe.textContent).not.toContain('delivery_to')
      await waitFor(() => {
        const last = deliveryUrls.filter(url => url.includes('limit=50')).at(-1)
        expect(last).toContain('status=failed')
        expect(last).toContain(`date_from=${encodeURIComponent(failedWindowFrom())}`)
        expect(last).not.toContain('channel=')
      })
      expect(screen.queryByRole('button', { name: /^Show \d+ failed$/ })).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not offer "Show N failed" when a status filter is already set', async () => {
    tabCounts.value = { openIncidents: undefined, failedDeliveries: 4 }
    mockDeliveryLog()
    renderLog('/p/demo/alerting?section=audit&delivery_status=sent')

    await screen.findByRole('combobox', { name: /^Status filter/ })
    expect(screen.queryByRole('button', { name: /^Show \d+ failed$/ })).toBeNull()
  })

  it('keeps the reader on the log when the ?scan= that opened it is cleared', async () => {
    // Arriving by `?scan=` alone lands on the log by DEFAULT — there is no
    // `section=`. Clearing that scan used to leave nothing that said "log",
    // and the page fell back to the Inbox.
    const deliveryUrls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-deliveries')) {
        deliveryUrls.push(url)
        return jsonResponse({ items: [makeDelivery()], total: 1 })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (/\/alert-inbox(\?|$)/.test(url)) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/monitors-summary')) {
        return jsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })
      }
      if (url.includes('/scans')) return jsonResponse([{ id: '5c0a1d2e-0000-4000-8000-000000000001', name: 'Snowplow Events (iOS)' }])
      const ambient = matchAmbientGet(input, ['ai-status', 'anomaly-settings', 'members', 'users'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?scan=5c0a1d2e-0000-4000-8000-000000000001']}>
          <LocationProbe />
          <ProjectAlertingTab slug="demo" focusScanId="5c0a1d2e-0000-4000-8000-000000000001" />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: /Clear filters/ }))

    expect(await screen.findByText(/delivery-location:\?section=audit$/)).toBeInTheDocument()
  })
})

// The strip itself as a triage signal: "Inbox 3", "Delivery log 2".
describe('ProjectAlertingTab — counts on the section tabs', () => {
  afterEach(() => {
    tabCounts.value = { openIncidents: undefined, failedDeliveries: undefined }
  })

  it('counts open incidents on Inbox and failed deliveries on Delivery log', async () => {
    tabCounts.value = { openIncidents: 3, failedDeliveries: 2 }
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], { inbox: [makeInboxGroup()] })
    renderTab('inbox')

    expect(await screen.findByRole('tab', { name: 'Inbox (3)' })).toBeInTheDocument()
    // Worded, on screen and in the name: a bare red "2" beside "Inbox 3" read as
    // more incidents, and it counts deliveries that failed.
    const deliveryLog = screen.getByRole('tab', { name: 'Delivery log (2 failed in the last 30 days)' })
    expect(deliveryLog).toHaveTextContent('2 failed')
    // Rules and Destinations carry no count of their own.
    expect(screen.getByRole('tab', { name: 'Rules' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Destinations' })).toBeInTheDocument()
  })

  it('leaves a zero off the tab rather than printing "Inbox 0"', async () => {
    tabCounts.value = { openIncidents: 0, failedDeliveries: 0 }
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], { inbox: [makeInboxGroup()] })
    renderTab('inbox')

    expect(await screen.findByRole('tab', { name: 'Inbox' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Delivery log' })).toBeInTheDocument()
  })
})
