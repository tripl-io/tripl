import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { at } from '@/test/at'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  jsonResponse,
  makeDestination,
  makeInboxGroup,
  makeRule,
  pickInboxStatus,
} from '@/test/projectAlerting.test-helpers'
import type { AlertInboxGroup } from '@/types'

import ProjectAlertingTab from './ProjectAlertingTab'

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

vi.mock('./alerting/useAlertingTabCounts', () => ({
  useAlertingTabCounts: () => ({ openIncidents: undefined, failedDeliveries: undefined }),
}))

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ProjectAlertingTab — the Inbox is a queue you can get to the bottom of', () => {
  /**
   * An inbox server that actually pages and filters, so the list controls are
   * exercised against the contract rather than against a stub that ignores
   * them. `pageSize` is the server's own cap: the client asks for 50, and a
   * smaller answer is what forces the accumulate path that "Show more" is.
   */
  function mockPagedInbox(
    groups: AlertInboxGroup[],
    { pageSize = 50, pinned = null as AlertInboxGroup | null } = {},
  ) {
    const inboxUrls: string[] = []

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (/\/alert-inbox\/[^/?]+$/.test(url)) {
        if (!pinned) return new Response('null', { status: 404 })
        return jsonResponse(pinned)
      }
      if (url.includes('/alert-inbox')) {
        inboxUrls.push(url)
        const params = new URL(url, 'http://test').searchParams
        const status = params.get('status')
        const offset = Number(params.get('offset') ?? '0')
        const matching = status ? groups.filter(group => group.status === status) : groups
        return jsonResponse({
          items: matching.slice(offset, offset + pageSize),
          total: matching.length,
        })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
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

    return { inboxUrls }
  }

  /** The route's own wiring: the path id is the delivery id, `?incident=` the incident. */
  function RouteBoundTab() {
    const { itemId } = useParams()
    const [params] = useSearchParams()
    return (
      <ProjectAlertingTab
        slug="demo"
        focusDeliveryId={itemId}
        focusIncidentId={params.get('incident') ?? undefined}
      />
    )
  }

  /** Exposes the live URL so the `?status=` round trip is assertable. */
  function LocationProbe() {
    const location = useLocation()
    return <div>alerting-location:{location.pathname}{location.search}</div>
  }

  function renderInboxTab(
    focusIncidentId?: string,
    entry = '/p/demo/alerting?section=inbox',
  ) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[entry]}>
          <LocationProbe />
          <ProjectAlertingTab slug="demo" focusIncidentId={focusIncidentId} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  // `/alerting/:itemId` is a delivery id by contract, but `#incident-` anchors
  // hand it an incident id: that used to land on the Delivery log with an error.
  it('opens the incident when the path id is not a delivery but an incident', async () => {
    mockPagedInbox([makeInboxGroup()], {
      pinned: makeInboxGroup({ correlation_group_id: 'grp-old', scope_ref: 'scope-old' }),
    })
    const inner = vi.mocked(globalThis.fetch).getMockImplementation()!
    vi.mocked(globalThis.fetch).mockImplementation(async (input, init) => {
      if (/\/alert-deliveries\/grp-old$/.test(String(input))) {
        return new Response(JSON.stringify({ detail: 'Alert delivery not found' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return inner(input, init)
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/settings/alerting/grp-old']}>
          <LocationProbe />
          <Routes>
            <Route
              path="/p/demo/settings/alerting/:itemId?"
              element={<RouteBoundTab />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText('alerting-location:/p/demo/settings/alerting?incident=grp-old'),
    ).toBeInTheDocument()
    await waitFor(() => expect(document.getElementById('incident-grp-old')).not.toBeNull())
  })

  it('asks for a full page of open incidents, until a filter says otherwise', async () => {
    const { inboxUrls } = mockPagedInbox([makeInboxGroup()])
    renderInboxTab()

    await screen.findByText(/Showing 1 of 1/)
    // 20 was tighter than the endpoint's own default of 50 while doing
    // identical database work.
    expect(inboxUrls[0]).toContain('limit=50')
    expect(inboxUrls[0]).toContain('offset=0')
    // The triage queue opens on Open, and standing on the default is
    // not a filter the reader set, so there is nothing to clear.
    expect(inboxUrls[0]).toContain('status=open')
    expect(screen.queryByRole('button', { name: /Clear filters/ })).toBeNull()
  })

  it('asks for every status on ?status=all', async () => {
    const { inboxUrls } = mockPagedInbox([makeInboxGroup()])
    renderInboxTab(undefined, '/p/demo/alerting?section=inbox&status=all')

    await screen.findByText(/Showing 1 of 1/)
    for (const url of inboxUrls) expect(url).not.toContain('status=')
  })

  it('narrows to one status, and back, without stranding the offset', async () => {
    const { inboxUrls } = mockPagedInbox([
      makeInboxGroup(),
      makeInboxGroup({
        correlation_group_id: 'grp-2',
        status: 'muted',
        muted: true,
        muted_until: '2026-08-19T10:00:00Z',
        scope_names: ['checkout_started'],
        scope_ref: 'scope-2',
      }),
    ])
    renderInboxTab(undefined, '/p/demo/alerting?section=inbox&status=all')

    await screen.findByText(/Showing 2 of 2/)
    // Muting freezes a row's sort key, so a muted incident sinks past the page
    // boundary in about a day while the mute lasts a week — and the only
    // control that lifts it lives on the card that muting hides.
    await pickInboxStatus('Muted')

    await waitFor(() => expect(inboxUrls.at(-1)).toContain('status=muted'))
    expect(await screen.findByText(/Showing 1 of 1/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Unmute checkout_started/ })).toBeInTheDocument()

    // Back to All: a fresh first page, never an offset left pointing into a
    // set that no longer exists.
    await pickInboxStatus('Any')
    await waitFor(() => {
      expect(inboxUrls.at(-1)).not.toContain('status=')
      expect(inboxUrls.at(-1)).toContain('offset=0')
    })
  })

  // An incident card links to its scope's monitoring page, off this route
  // entirely — so with the filter in component state, checking one metric and
  // pressing Back handed the operator all 93 incidents again, and a narrowed
  // queue could not be pasted to a colleague.
  it('reads the status filter from ?status= so a narrowed queue is linkable', async () => {
    const { inboxUrls } = mockPagedInbox([
      makeInboxGroup({ status: 'muted', muted: true, muted_until: '2026-08-19T10:00:00Z' }),
    ])
    renderInboxTab(undefined, '/p/demo/alerting?section=inbox&status=muted')

    // Narrowed from the first request, with no unfiltered page in between.
    await waitFor(() => expect(inboxUrls.length).toBeGreaterThan(0))
    for (const url of inboxUrls) {
      expect(url).toContain('status=muted')
    }
    // The chips render with the panel, which lands after the first page
    // resolves — the request firing is not enough to assert on them.
    expect(await screen.findByRole('combobox', { name: /^Status filter/ })).toHaveTextContent(
      /Status:\s*Muted/,
    )
  })

  it('writes the filter back to ?status=, and clears the parameter on All', async () => {
    mockPagedInbox([makeInboxGroup()])
    renderInboxTab()

    await screen.findByText(/Showing 1 of 1/)
    await pickInboxStatus('Resolved')
    expect(
      await screen.findByText(
        'alerting-location:/p/demo/alerting?section=inbox&status=resolved',
      ),
    ).toBeInTheDocument()

    // ...and "All" is spelled out, because no key now means Open...
    await pickInboxStatus('Any')
    expect(
      await screen.findByText('alerting-location:/p/demo/alerting?section=inbox&status=all'),
    ).toBeInTheDocument()

    // ...while Open, the default, drops the key.
    await pickInboxStatus('Open')
    expect(
      await screen.findByText('alerting-location:/p/demo/alerting?section=inbox'),
    ).toBeInTheDocument()
  })

  it('degrades an unknown ?status= to All rather than showing an empty queue', async () => {
    const { inboxUrls } = mockPagedInbox([makeInboxGroup()])
    renderInboxTab(undefined, '/p/demo/alerting?section=inbox&status=not-a-status')

    await screen.findByText(/Showing 1 of 1/)
    for (const url of inboxUrls) {
      expect(url).not.toContain('status=')
    }
    expect(screen.getByRole('combobox', { name: /^Status filter/ })).toHaveTextContent(/Status:\s*Any/)
  })

  it('loads the rest of the queue instead of replacing what is on screen', async () => {
    const groups = Array.from({ length: 3 }, (_, index) =>
      makeInboxGroup({
        correlation_group_id: `grp-${index}`,
        scope_ref: `scope-${index}`,
        scope_names: [`event_${index}`],
      }),
    )
    const { inboxUrls } = mockPagedInbox(groups, { pageSize: 2 })
    renderInboxTab()

    expect(await screen.findByText('Showing 2 of 3 · last 30 days + still silenced')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show more (1 left)' }))

    // Appended, not swapped: the third row joins the first two.
    expect(await screen.findByText('Showing 3 of 3 · last 30 days + still silenced')).toBeInTheDocument()
    expect(screen.getByText('event_0')).toBeInTheDocument()
    expect(screen.getByText('event_2')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Show more/ })).toBeNull()
    expect(inboxUrls.at(-1)).toContain('offset=2')
  })

  it('clears the status AND the other filters on Show all, in one step', async () => {
    // Two setter calls in one click: react-router builds each from the params of
    // the last render, so the filter write put back the status the first call
    // had just removed and the list stayed empty.
    mockPagedInbox([makeInboxGroup()])
    renderInboxTab(undefined, '/p/demo/alerting?section=inbox&status=muted&direction=drop')

    fireEvent.click(await screen.findByRole('button', { name: 'Show all' }))

    // Every status, not the default Open queue.
    expect(
      await screen.findByText('alerting-location:/p/demo/alerting?section=inbox&status=all'),
    ).toBeInTheDocument()
  })

  it('shows an incident once when a refetch shifts it across the page seam', async () => {
    // Paging is by offset under a 60s refetch. An incident inserted at the head
    // between page 1 and "Show more" starts page 2 one row early, so its first
    // row is page 1's last one again — two cards under one React key.
    const groups = Array.from({ length: 3 }, (_, index) =>
      makeInboxGroup({
        correlation_group_id: `grp-${index}`,
        scope_ref: `scope-${index}`,
        scope_names: [`event_${index}`],
      }),
    )
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (/\/alert-inbox(\?|$)/.test(url)) {
        const offset = Number(new URL(url, 'http://test').searchParams.get('offset') ?? '0')
        return jsonResponse({
          items: offset === 0 ? groups.slice(0, 2) : groups.slice(1, 3),
          total: 3,
          window_truncated_at: null,
        })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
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
    renderInboxTab()

    fireEvent.click(await screen.findByRole('button', { name: 'Show more (1 left)' }))

    expect(await screen.findByText('event_2')).toBeInTheDocument()
    expect(document.querySelectorAll('[id="incident-grp-1"]')).toHaveLength(1)
    expect(screen.getAllByText('event_1')).toHaveLength(1)
  })

  it('continues "Show more" from the server cursor, not an offset', async () => {
    // An incident on page 1 acknowledged before "Show more" sorts DOWN past the
    // seam; with an offset page 2 would start one row late and never serve the
    // next one. The cursor continues after the last row the page holds.
    const groups = Array.from({ length: 3 }, (_, index) =>
      makeInboxGroup({
        correlation_group_id: `grp-${index}`,
        scope_ref: `scope-${index}`,
        scope_names: [`event_${index}`],
      }),
    )
    const inboxUrls: URL[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (/\/alert-inbox(\?|$)/.test(url)) {
        const parsed = new URL(url, 'http://test')
        inboxUrls.push(parsed)
        const cursor = parsed.searchParams.get('cursor')
        return jsonResponse(
          cursor === 'after-grp-1'
            ? { items: groups.slice(2), total: 3, window_truncated_at: null, next_cursor: null }
            : {
                items: groups.slice(0, 2),
                total: 3,
                window_truncated_at: null,
                next_cursor: 'after-grp-1',
              },
        )
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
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
    renderInboxTab()

    fireEvent.click(await screen.findByRole('button', { name: 'Show more (1 left)' }))

    expect(await screen.findByText('event_2')).toBeInTheDocument()
    const loadMore = inboxUrls.find((url) => url.searchParams.has('cursor'))
    expect(loadMore?.searchParams.get('cursor')).toBe('after-grp-1')
    expect(loadMore?.searchParams.has('offset')).toBe(false)
    // The server said this was the last page.
    expect(screen.queryByRole('button', { name: /Show more/ })).not.toBeInTheDocument()
  })

  it('pins a deep-linked incident the list does not contain', async () => {
    // The alert a reader is holding names an incident that aged past the newest
    // page hours ago. `?incident=` used to only pre-expand a card it never
    // fetched, so the link rendered nothing at all.
    mockPagedInbox([makeInboxGroup()], {
      pinned: makeInboxGroup({
        correlation_group_id: 'grp-old',
        scope_names: ['settings/choose_model'],
        scope_ref: 'scope-old',
      }),
    })
    renderInboxTab('grp-old')

    expect(await screen.findByText(/Opened by link, outside the list below/)).toBeInTheDocument()
    expect(screen.getByText('settings/choose_model')).toBeInTheDocument()
  })
})

describe('ProjectAlertingTab — an inbox action reports on its own row', () => {
  function mockInboxWithHeldAction(groups: AlertInboxGroup[]) {
    let releaseAction: ((value: Response) => void) | null = null
    const actionBodies: Record<string, unknown>[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-inbox/') && url.endsWith('/actions')) {
        actionBodies.push(JSON.parse(String(init?.body)))
        return new Promise<Response>(resolve => {
          releaseAction = () =>
            resolve(
              jsonResponse({
                group: { ...groups[0], status: 'acknowledged' },
                overrides_written: null,
              }),
            )
        })
      }
      if (/\/alert-inbox(\?|$)/.test(url)) {
        return jsonResponse({ items: groups, total: groups.length })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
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
    return { actionBodies, release: () => releaseAction?.(new Response()) }
  }

  it('greys out the row it is acting on and leaves the rest of the list live', async () => {
    mockInboxWithHeldAction([
      makeInboxGroup(),
      makeInboxGroup({
        correlation_group_id: 'grp-2',
        scope_ref: 'scope-2',
        scope_names: ['checkout_started'],
      }),
    ])
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=inbox']}>
          <ProjectAlertingTab slug="demo" />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    const acks = await screen.findAllByRole('button', { name: /^Acknowledge / })
    expect(acks).toHaveLength(2)
    fireEvent.click(at(acks, 0))

    // One shared `isActionPending` used to disable all ~80 buttons on the page,
    // so triage was strictly serial and the row you touched showed nothing.
    await waitFor(() => expect(acks[0]).toBeDisabled())
    expect(acks[1]).toBeEnabled()
  })

  it('keeps the first card busy when a second card acts before it settles', async () => {
    mockInboxWithHeldAction([
      makeInboxGroup(),
      makeInboxGroup({
        correlation_group_id: 'grp-2',
        scope_ref: 'scope-2',
        scope_names: ['checkout_started'],
      }),
    ])
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=inbox']}>
          <ProjectAlertingTab slug="demo" />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    const acks = await screen.findAllByRole('button', { name: /^Acknowledge / })
    fireEvent.click(at(acks, 0))
    await waitFor(() => expect(acks[0]).toBeDisabled())

    // Card B acts while A is still in flight. With one shared mutation, A's
    // pending state was read off the LATEST variables — B's — so A's buttons
    // came back to life and a second Ack could go out behind the first.
    fireEvent.click(screen.getByRole('button', { name: /^Resolve checkout_started/ }))
    await waitFor(() => expect(acks[1]).toBeDisabled())
    expect(acks[0]).toBeDisabled()
  })

  it('sends the note the card is holding, and can send one on its own', async () => {
    const { actionBodies } = mockInboxWithHeldAction([makeInboxGroup()])
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=inbox']}>
          <ProjectAlertingTab slug="demo" />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Add note' }))
    fireEvent.change(screen.getByRole('textbox', { name: /^Note on payment_failed/ }), {
      target: { value: 'expected, we retired these screens' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save note' }))

    // `note` records the comment and moves nothing: documenting why something
    // was a false positive used to require first undoing the false positive.
    await waitFor(() => expect(actionBodies).toHaveLength(1))
    expect(actionBodies[0]).toEqual({
      action: 'note',
      note: 'expected, we retired these screens',
    })
  })
})
