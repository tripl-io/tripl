import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { alertingApi } from '@/api/alerting'
import { AuthContext } from '@/components/auth-context'
import { alertInboxKey } from '@/lib/queryKeys'
import { at } from '@/test/at'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  authValue,
  jsonResponse,
  makeDestination,
  makeInboxGroup,
  makeRule,
  mockAlertingFetch,
  renderTab,
} from '@/test/projectAlerting.test-helpers'
import type { AlertDestination, AlertInboxGroup } from '@/types'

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

const { toastError } = vi.hoisted(() => ({
  toastError: vi.fn(),
}))
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: toastError },
  Toaster: () => null,
}))

vi.mock('./alerting/useAlertingTabCounts', () => ({
  useAlertingTabCounts: () => ({ openIncidents: undefined, failedDeliveries: undefined }),
}))

afterEach(() => {
  vi.restoreAllMocks()
  toastError.mockClear()
})

describe('ProjectAlertingTab — a note that is wrong can be taken back', () => {
  /** Records the action request body and never answers it */
  function mockInboxCapturingAction(groups: AlertInboxGroup[]) {
    const actionBodies: Record<string, unknown>[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-inbox/') && url.endsWith('/actions')) {
        actionBodies.push(JSON.parse(String(init?.body)))
        return new Promise<Response>(() => {})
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
    return { actionBodies }
  }

  function renderInbox() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/p/demo/alerting?section=inbox']}>
          <ProjectAlertingTab slug="demo" />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it('sends the empty string the server reads as "delete this"', async () => {
    // `_apply_inbox_action_to_state` writes `state.note = note.strip() or None`,
    // so an empty string clears the column and both schemas keep it valid for
    // exactly that. The page spread was `...(draft ? { note: draft } : {})`,
    // which omitted the key — and an omitted note means "leave the stored one
    // alone", so emptying the box could not reach the one request it was making.
    const { actionBodies } = mockInboxCapturingAction([
      makeInboxGroup({ note: 'wrong, this was the ios release' }),
    ])
    renderInbox()

    fireEvent.click(await screen.findByRole('button', { name: 'Clear note' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete note' }))

    await waitFor(() => expect(actionBodies).toHaveLength(1))
    expect(actionBodies[0]).toEqual({ action: 'note', note: '' })
    expect('note' in at(actionBodies, 0)).toBe(true)
  })

  it('asks before clearing, so a second press after a save cannot delete the note', async () => {
    const { actionBodies } = mockInboxCapturingAction([
      makeInboxGroup({ note: 'saved a moment ago' }),
    ])
    renderInbox()

    fireEvent.click(await screen.findByRole('button', { name: 'Clear note' }))
    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())

    fireEvent.keyDown(screen.getByRole('textbox', { name: /^Note on payment_failed/ }), {
      key: 'Enter',
      ctrlKey: true,
    })
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Delete the note')
    expect(actionBodies).toHaveLength(0)
  })

  it('still leaves a stored note alone when some other action is taken', async () => {
    // The other half of the same spread, and the reason it cannot simply always
    // send the key: acknowledging an incident with an untouched note box must
    // not erase what somebody wrote on it earlier.
    const { actionBodies } = mockInboxCapturingAction([
      makeInboxGroup({ note: 'still true, still relevant' }),
    ])
    renderInbox()

    fireEvent.click(await screen.findByRole('button', { name: 'Acknowledge payment_failed' }))

    await waitFor(() => expect(actionBodies).toHaveLength(1))
    expect(actionBodies[0]).toEqual({ action: 'acknowledge' })
    expect('note' in at(actionBodies, 0)).toBe(false)
  })
})

describe('ProjectAlertingTab — a config write reaches the incident views', () => {
  /**
   * The production cache policy, not the test default.
   *
   * `staleTime: 60_000` (main.tsx) is the whole defect: without an invalidation
   * the Inbox keeps serving the incidents a rule delete just destroyed for a
   * further minute, and every button on them 404s. A client with the default
   * `staleTime: 0` would refetch on the way back regardless and prove nothing.
   */
  function renderWithProductionCache(section: 'inbox' | 'monitors' | 'destinations') {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 60_000 } },
    })
    return render(
      <AuthContext.Provider value={authValue('member')}>
        <QueryClientProvider client={queryClient}>
          <MemoryRouter initialEntries={[`/p/demo/alerting?section=${section}`]}>
            <ProjectAlertingTab slug="demo" />
          </MemoryRouter>
        </QueryClientProvider>
      </AuthContext.Provider>,
    )
  }

  /** Records every URL asked for, so a refetch is counted rather than assumed. */
  function mockCountedFetch() {
    const urls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      urls.push(url)
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse([makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
      if (/\/alert-inbox(\?|$)/.test(url)) {
        return jsonResponse({ items: [makeInboxGroup()], total: 1 })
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
    return {
      urls,
      inboxRequests: () => urls.filter(url => /\/alert-inbox(\?|$)/.test(url)),
      // The unfiltered probe that decides whether the page collapses into
      // guided setup — one row is the whole request.
      probeRequests: () => urls.filter(url => url.includes('/alert-deliveries') && url.includes('limit=1')),
    }
  }

  /** Delete the one rule on the card, through its confirm. */
  async function deleteTheRule() {
    // Delete sits behind the row's "More actions" menu.
    fireEvent.keyDown(
      await screen.findByRole('button', { name: 'More actions for payment_failed spike' }),
      { key: 'Enter' },
    )
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete rule payment_failed spike' }))
    const confirmButton = await screen.findByRole('button', { name: 'Delete' })
    // The confirm resolves a microtask after the click, so the write starts
    // inside this act and not after it.
    await act(async () => {
      fireEvent.click(confirmButton)
    })
  }

  it('refetches the delivery-history probe the moment a rule is deleted', async () => {
    const remove = vi.spyOn(alertingApi, 'deleteRule').mockResolvedValue(undefined)
    const { probeRequests } = mockCountedFetch()
    // Rules — and therefore the delete that starts this — live on Monitors now.
    renderWithProductionCache('monitors')

    await waitFor(() => expect(probeRequests().length).toBeGreaterThan(0))
    const before = probeRequests().length
    await deleteTheRule()

    // The probe is an active query, so it refetches immediately — the direct
    // proof that a config write now invalidates the delivery side at all.
    await waitFor(() => expect(remove).toHaveBeenCalled())
    await waitFor(() => expect(probeRequests().length).toBeGreaterThan(before))
  })

  it('refetches the Inbox on the way back to it, instead of listing deleted incidents', async () => {
    vi.spyOn(alertingApi, 'deleteRule').mockResolvedValue(undefined)
    const { inboxRequests } = mockCountedFetch()
    renderWithProductionCache('inbox')

    await screen.findByText(/Showing 1 of 1/)
    const before = inboxRequests().length

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Rules' }))
    await deleteTheRule()
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Inbox' }))

    // Without the invalidation this stays where it was for a full minute: the
    // incidents the delete destroyed are still on screen, and every button on
    // them 404s through _get_or_create_correlation_state.
    await waitFor(() => expect(inboxRequests().length).toBeGreaterThan(before))
  })

  it('polls the Inbox, so a page held open during an incident is not frozen', async () => {
    // The configuration panel beside it polled every 60s while the triage queue
    // — the one thing on this page that changes without the reader — did not: a
    // new incident never appeared and a colleague's Ack never showed.
    vi.useFakeTimers()
    try {
      const { inboxRequests } = mockCountedFetch()
      renderWithProductionCache('inbox')

      // `waitFor` cannot drive vitest's fake clock (it only detects jest's), so
      // the timers are advanced explicitly and the assertions are synchronous.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10)
      })
      const loaded = inboxRequests().length
      expect(loaded).toBeGreaterThan(0)

      // Nothing was clicked and nothing regained focus: the only thing that can
      // ask again is the interval.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000)
      })
      expect(inboxRequests().length).toBeGreaterThan(loaded)
    } finally {
      vi.useRealTimers()
    }
  })
})

// `hasRules` is read off the destinations list, which defaults to `[]` — so a
// failed list used to leave a project full of incidents reading "No rules yet,
// so nothing can raise an incident" forever, with the list hidden.
describe('ProjectAlertingTab — the Inbox when destinations will not load', () => {
  it('lists the incidents anyway and says what failed', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-destinations')) {
        return new Response(JSON.stringify({ detail: 'Database unavailable' }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
      if (/\/alert-inbox(\?|$)/.test(url)) {
        return jsonResponse({ items: [makeInboxGroup()], total: 1, window_truncated_at: null })
      }
      if (url.includes('/monitors-summary')) {
        return jsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })
      }
      if (url.includes('/scans')) return jsonResponse([])
      const ambient = matchAmbientGet(input, ['ai-status', 'anomaly-settings', 'members', 'users'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
    renderTab('inbox')

    expect(await screen.findByText('payment_failed')).toBeInTheDocument()
    expect(
      await screen.findByText(/Could not load alert destinations and rules/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'No alert rules yet' })).toBeNull()
  })
})

// The counts arrived on every inbox page but the page's merged view of its
// pages dropped them, so the Status filter never showed one.
describe('ProjectAlertingTab — status counts reach the Status filter', () => {
  it('shows each status option with its incident count', async () => {
    const spy = mockAlertingFetch([makeDestination({ rules: [makeRule()] })], {
      inbox: [makeInboxGroup()],
    })
    const answer = spy.getMockImplementation()!
    spy.mockImplementation(async (input, init) => {
      if (/\/alert-inbox(\?|$)/.test(String(input))) {
        return jsonResponse({
          items: [makeInboxGroup()],
          total: 1,
          window_truncated_at: null,
          status_counts: { open: 1, acknowledged: 2, muted: 0, resolved: 4, false_positive: 0 },
        })
      }
      return answer(input, init)
    })
    renderTab('inbox')

    await screen.findByText('payment_failed')
    fireEvent.click(screen.getByRole('combobox', { name: /^Status filter/ }))
    expect(await screen.findByRole('option', { name: 'Open · 1' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Resolved · 4' })).toBeInTheDocument()
  })
})

describe('ProjectAlertingTab — what is on screen survives a failed or changed refetch', () => {
  interface Server {
    list: () => Response
    pinned?: () => Response
    destinations?: AlertDestination[]
    onDelete?: (url: string) => Promise<Response>
  }

  const failed = () => new Response(JSON.stringify({ detail: 'Bad gateway' }), { status: 502 })
  const list = (items: AlertInboxGroup[]) => () =>
    jsonResponse({ items, total: items.length, window_truncated_at: null, next_cursor: null })

  function mockServer(server: Server) {
    return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (init?.method === 'DELETE' && server.onDelete) return server.onDelete(url)
      if (url.endsWith('/bulk-actions')) {
        return jsonResponse({ groups: [makeInboxGroup({ note: 'why' })] })
      }
      if (url.endsWith('/actions')) {
        return jsonResponse({
          group: makeInboxGroup({ note: 'why' }),
          overrides_written: null,
        })
      }
      if (/\/alert-inbox\/[^/?]+$/.test(url)) return (server.pinned ?? failed)()
      if (url.includes('/alert-inbox')) return server.list()
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-destinations')) {
        return jsonResponse(server.destinations ?? [makeDestination({ rules: [makeRule()] })])
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
      if (url.includes('/monitors-summary')) {
        return jsonResponse({ monitors: [], firing_count: 0, warning_count: 0, healthy_count: 0, total: 0 })
      }
      if (url.includes('/event-types')) return jsonResponse([])
      if (url.includes('/scans')) return jsonResponse([])
      const ambient = matchAmbientGet(input, ['ai-status', 'anomaly-settings', 'members', 'users'], init)
      if (ambient) return ambient
      throw recordUnhandledFetch(url)
    })
  }

  function renderAt(section: 'inbox' | 'destinations', focusIncidentId?: string) {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 60_000 } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[`/p/demo/alerting?section=${section}`]}>
          <ProjectAlertingTab slug="demo" focusIncidentId={focusIncidentId} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    return queryClient
  }

  afterEach(() => {
    vi.useRealTimers()
  })

  it('keeps the cards and the selection when a background refresh of the inbox fails', async () => {
    let down = false
    mockServer({ list: () => (down ? failed() : list([makeInboxGroup()])()) })
    const queryClient = renderAt('inbox')
    fireEvent.click(await screen.findByRole('checkbox', { name: /^Select .* on payment_failed/ }))

    down = true
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: alertInboxKey('demo') })
    })

    expect(await screen.findByText(/Could not refresh the inbox/)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: /^Select .* on payment_failed/ })).toBeChecked()
    expect(screen.queryByText(/Could not load the inbox/)).toBeNull()
  })

  it('polls the incident opened by link, and drops it once it is gone', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let pinned = () => jsonResponse(makeInboxGroup({ correlation_group_id: 'grp-old', scope_names: ['first_name'] }))
    mockServer({ list: list([makeInboxGroup()]), pinned: () => pinned() })
    renderAt('inbox', 'grp-old')
    expect(await screen.findByText('first_name')).toBeInTheDocument()

    pinned = () => jsonResponse(makeInboxGroup({ correlation_group_id: 'grp-old', scope_names: ['later_name'] }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(61_000)
    })
    expect(await screen.findByText('later_name')).toBeInTheDocument()

    pinned = () => new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(61_000)
    })
    await waitFor(() => expect(screen.queryByText('later_name')).toBeNull())
  })

  it('reports an incident that is already gone once, and stops asking for it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    toastError.mockClear()
    let asked = 0
    mockServer({
      list: list([makeInboxGroup()]),
      pinned: () => {
        asked += 1
        return new Response(JSON.stringify({ detail: 'Incident not found' }), { status: 404 })
      },
    })
    renderAt('inbox', 'grp-old')
    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(121_000)
    })
    expect(asked).toBe(1)

    // An action invalidates the card's key, which asks again.
    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge payment_failed' }))
    await waitFor(() => expect(asked).toBe(2))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(toastError).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['one incident', async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Acknowledge payment_failed' }))
    }],
    ['a selection', async () => {
      fireEvent.click(await screen.findByRole('checkbox', { name: /^Select .* on payment_failed/ }))
      fireEvent.click(await screen.findByRole('button', { name: 'Acknowledge 1 selected incident' }))
    }],
  ])('refetches the incident opened by link after an action on %s', async (_what, act_) => {
    let asked = 0
    mockServer({
      list: list([makeInboxGroup()]),
      pinned: () => {
        asked += 1
        return jsonResponse(makeInboxGroup({ correlation_group_id: 'grp-old', scope_names: ['first_name'] }))
      },
    })
    renderAt('inbox', 'grp-old')
    await screen.findByText('first_name')

    await act_()

    await waitFor(() => expect(asked).toBe(2))
  })

  it('marks the other filters\' cached lists stale after a note is saved', async () => {
    mockServer({ list: list([makeInboxGroup()]) })
    const queryClient = renderAt('inbox')
    const other = [...alertInboxKey('demo'), 'another-filter']
    queryClient.setQueryData(other, { pages: [], pageParams: [] })

    fireEvent.click(await screen.findByRole('button', { name: 'Add note' }))
    fireEvent.change(screen.getByRole('textbox', { name: /^Note on payment_failed/ }), {
      target: { value: 'why' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save note' }))

    await waitFor(() => expect(queryClient.getQueryState(other)?.isInvalidated).toBe(true))
  })

  it('marks the other cached lists stale after a note on a selection too', async () => {
    mockServer({ list: list([makeInboxGroup()]) })
    const queryClient = renderAt('inbox')
    const other = [...alertInboxKey('demo'), 'another-filter']
    queryClient.setQueryData(other, { pages: [], pageParams: [] })

    fireEvent.click(await screen.findByRole('checkbox', { name: /^Select .* on payment_failed/ }))
    fireEvent.click(await screen.findByRole('button', { name: /^Add a note to 1 selected/ }))
    fireEvent.change(screen.getByRole('textbox', { name: /^Note on 1 selected/ }), {
      target: { value: 'why' },
    })
    fireEvent.click(screen.getByRole('button', { name: /^Save this note on 1 selected/ }))

    await waitFor(() => expect(queryClient.getQueryState(other)?.isInvalidated).toBe(true))
  })

  it('sends a second destination delete while the first is still in flight', async () => {
    const deleted: string[] = []
    mockServer({
      list: list([]),
      destinations: [
        makeDestination(),
        makeDestination({ id: 'dest-2', name: 'Second Slack' }),
      ],
      onDelete: url => {
        deleted.push(url)
        return new Promise<Response>(() => {})
      },
    })
    renderAt('destinations')

    for (const name of ['Main Slack', 'Second Slack']) {
      fireEvent.click(await screen.findByRole('button', { name: `Delete destination ${name}` }))
      const dialog = await screen.findByRole('alertdialog')
      fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    }

    await waitFor(() => expect(deleted).toHaveLength(2))
    for (const name of ['Main Slack', 'Second Slack']) {
      expect(screen.getByRole('button', { name: `Delete destination ${name}` })).toBeDisabled()
    }
  })
})
