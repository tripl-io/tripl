import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { ActiveProjectContext } from '@/components/active-project-context'
import { AuthContext } from '@/components/auth-context'
import { at } from '@/test/at'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import { viewerProject, type Persona } from '@/test/persona'
import {
  authValue,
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

const { toastSuccess } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
}))
vi.mock('sonner', () => ({
  toast: { success: toastSuccess, error: vi.fn() },
  Toaster: () => null,
}))

vi.mock('./alerting/useAlertingTabCounts', () => ({
  useAlertingTabCounts: () => ({ openIncidents: undefined, failedDeliveries: undefined }),
}))

afterEach(() => {
  vi.restoreAllMocks()
  toastSuccess.mockClear()
})

describe('ProjectAlertingTab — an open-ended mute is confirmed and sent explicitly', () => {
  /**
   * Records the action request body and never answers it.
   *
   * Holding the response keeps the assertion on the REQUEST — the only thing
   * under test here — and keeps the success toast out of a test with no
   * `<Toaster />` mounted.
   */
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

  it('asks first, and posts muted_until: null with the key present', async () => {
    const { actionBodies } = mockInboxCapturingAction([makeInboxGroup()])
    renderInbox()

    // Named by the SCOPE, not the rule: `scopeSummary` joins `scope_names`, so
    // this fixture's button is "Mute payment_failed" while its rule happens to be
    // called "payment_failed spike".
    fireEvent.click(await screen.findByRole('button', { name: 'Mute payment_failed' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mute payment_failed until unmuted' }))

    // The confirmation was gated on `variables.mutedUntil` being truthy, so the
    // ONE mute that never lapses on its own — and can only be lifted by hand —
    // was the only mute on the page that went through without asking.
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText(/until you unmute it/i)).toBeInTheDocument()
    expect(within(dialog).getByText(/Nothing else is silenced/)).toBeInTheDocument()
    expect(within(dialog).queryByText(/Invalid Date/)).toBeNull()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Mute' }))

    // `null`, and the KEY IS PRESENT: the body was assembled with a
    // `action === 'mute' && mutedUntil` spread, which dropped `muted_until`
    // entirely for exactly this choice and posted a request that said nothing
    // about how long the silence lasts.
    await waitFor(() => expect(actionBodies).toHaveLength(1))
    expect(actionBodies[0]).toEqual({ action: 'mute', muted_until: null })
    expect('muted_until' in at(actionBodies, 0)).toBe(true)
  })

  it('still sends a timed mute as an instant', async () => {
    const { actionBodies } = mockInboxCapturingAction([makeInboxGroup()])
    renderInbox()

    fireEvent.click(await screen.findByRole('button', { name: 'Mute payment_failed' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mute payment_failed for 24h' }))

    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mute' }))

    await waitFor(() => expect(actionBodies).toHaveLength(1))
    const body = actionBodies[0] as { action: string; muted_until: string }
    expect(body.action).toBe('mute')
    expect(new Date(body.muted_until).getTime()).toBeGreaterThan(Date.now())
  })
})

describe('ProjectAlertingTab — several incidents, one decision', () => {
  /** The bar's accessible name, so its presence is one query in every test. */
  const BULK_BAR = 'Bulk incident actions'

  /*
   * The two checkboxes, named the way the cards name them: the REASON, then the
   * scope. Direction and signal kind are part of the correlation key, so one
   * scope firing both ways is two cards — and two checkboxes both announced
   * "Select checkout_started" would be two identical controls deciding two
   * different blast radii. Spelled out here rather than built from
   * `incidentReasonLabel` so these tests assert the English an operator hears
   * instead of re-running the helper that produces it.
   */
  const SELECT_FIRST = 'Select spike · volume on payment_failed'
  const SELECT_SECOND = 'Select spike · volume on checkout_started'

  const OTHER_GROUP = {
    correlation_group_id: 'grp-2',
    scope_ref: 'scope-2',
    scope_names: ['checkout_started'],
  }

  /**
   * An inbox server that also answers the batch route.
   *
   * It filters by status like the real one, because dropping rows out from
   * under a selection is half of what is under test here.
   */
  function mockInboxWithBulk(groups: AlertInboxGroup[]) {
    const bulkBodies: Record<string, unknown>[] = []
    const singleActionUrls: string[] = []
    // How many times the LIST has been re-read. A note moves no status, so the
    // batch route's `onSettled` skips invalidation for it, and counting the
    // requests is the only way to hold that.
    const listFetches = { count: 0 }

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      // Matched FIRST, ahead of the fetch-one-group pattern below. "bulk-actions"
      // is a literal segment sitting exactly where a correlation group id goes —
      // the same collision the router itself has to solve by registration order —
      // so a mock that tested the id shape first would answer the batch with a
      // single card and this whole block would pass against nothing.
      if (url.endsWith('/alert-inbox/bulk-actions')) {
        const body = JSON.parse(String(init?.body)) as {
          correlation_group_ids: string[]
          action: string
        }
        bulkBodies.push(body)
        return jsonResponse({
          // The contract: one rebuilt card per acted-on incident, in request
          // order after de-duplication.
          groups: body.correlation_group_ids.map(id => {
            const source = groups.find(group => group.correlation_group_id === id) ?? groups[0]
            // `note` moves NO status — that is the whole of what separates it
            // from the other four. A mock that "acknowledged" a note batch would
            // let a bug which really did move status pass unseen.
            if (body.action === 'note') return { ...source, correlation_group_id: id }
            return {
              ...source,
              correlation_group_id: id,
              status: body.action === 'mute' ? 'muted' : 'acknowledged',
              muted: body.action === 'mute',
            }
          }),
          batch_id: 'batch-1',
          // Always SENT and always null on this route: `false_positive` is the
          // only action that ratchets anything and it is refused here, so null
          // means "not applicable" and never "no scopes tightened".
          overrides_written: null,
        })
      }
      // Held, never answered: a bulk click that fell through to the
      // single-incident route would otherwise look like a success.
      if (url.includes('/alert-inbox/') && url.endsWith('/actions')) {
        singleActionUrls.push(url)
        return new Promise<Response>(() => {})
      }
      if (/\/alert-inbox\/[^/?]+$/.test(url)) return new Response('null', { status: 404 })
      if (/\/alert-inbox(\?|$)/.test(url)) {
        listFetches.count += 1
        const status = new URL(url, 'http://test').searchParams.get('status')
        const matching = status ? groups.filter(group => group.status === status) : groups
        return jsonResponse({ items: matching, total: matching.length })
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

    return { bulkBodies, singleActionUrls, listFetches }
  }

  /**
   * The Inbox section at one role. No role means no provider, i.e. "no role
   * information" — which writes (see lib/permissions.ts).
   *
   * `setRole` re-renders the SAME page with a different session, which is how
   * the role can be changed without unmounting anything: React keeps the subtree
   * mounted because the element type at every level is unchanged, so page state
   * — the selection above all — survives the switch. That is the only way to
   * exercise a gate that is downstream of a selection, and it is also the real
   * sequence, since `refresh()` can rewrite the session mid-visit. It is only
   * meaningful on a render that supplied a role to begin with: adding the
   * provider where there was none changes the tree shape and remounts the page,
   * taking the selection with it.
   */
  // `?status=all`: these fixtures mix open and muted incidents, and the inbox
  // opens on Open by default.
  function renderInboxSection(role?: Persona) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const treeAtRole = (current?: Persona) => {
      // The project provider is always there, so a demotion to `viewer` (a
      // project row, reported by the project) changes a value, not the shape.
      const tree = (
        <ActiveProjectContext.Provider value={current === 'viewer' ? viewerProject() : undefined}>
          <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={['/p/demo/alerting?section=inbox&status=all']}>
              <ProjectAlertingTab slug="demo" />
            </MemoryRouter>
          </QueryClientProvider>
        </ActiveProjectContext.Provider>
      )
      return current
        ? (
          <AuthContext.Provider value={authValue(current === 'viewer' ? 'member' : current)}>
            {tree}
          </AuthContext.Provider>
        )
        : tree
    }
    const view = render(treeAtRole(role))
    return {
      ...view,
      setRole: (next: Persona) => { view.rerender(treeAtRole(next)) },
    }
  }

  it('stays out of the way until incidents are picked, then counts them', async () => {
    mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    // A fixed bar over an untouched list is chrome charging rent on the queue
    // it sits on top of.
    expect(screen.queryByRole('region', { name: BULK_BAR })).toBeNull()

    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    const bar = screen.getByRole('region', { name: BULK_BAR })
    // The events bar's phrasing, unchanged: this is the second bulk surface in
    // the app and an operator who has met the first should not have to learn
    // that it is the same idea.
    expect(bar).toHaveTextContent('1 selected')

    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_SECOND }))
    expect(bar).toHaveTextContent('2 selected')

    // NOT on the bar, at any count. Direction is part of the correlation key,
    // so one scope's spike and drop are two incidents in this list, and marking
    // both would take two permanent ratchet steps on that scope for one human
    // decision. It stays available one incident at a time, which is what the
    // second assertion holds onto.
    expect(within(bar).queryByRole('button', { name: /false positive/i })).toBeNull()
    expect(screen.getAllByRole('button', { name: /as a false positive$/ })).toHaveLength(2)
  })

  it('acts on every picked incident in ONE request, and lets go of the selection', async () => {
    const { bulkBodies, singleActionUrls } = mockInboxWithBulk([
      makeInboxGroup(),
      makeInboxGroup(OTHER_GROUP),
    ])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    // Picked in reverse list order deliberately: the endpoint answers in
    // REQUEST order, so the order the boxes were ticked in is load-bearing and
    // must not be quietly re-sorted into the order the rows happen to render.
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_SECOND }))
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge 2 selected incidents' }))

    await waitFor(() => expect(bulkBodies).toHaveLength(1))
    // One request, not two. The whole point of bulk actions is that a screenful
    // of incidents is one decision and one audit batch, not N clicks.
    expect(bulkBodies[0]).toEqual({
      correlation_group_ids: ['grp-2', 'grp-1'],
      action: 'acknowledge',
    })
    // …and emphatically not N trips through the single-incident route.
    expect(singleActionUrls).toHaveLength(0)

    // The decision has been spent, so the selection that expressed it is gone —
    // otherwise the same batch is one stray click away from being applied twice.
    await waitFor(() => expect(screen.queryByRole('region', { name: BULK_BAR })).toBeNull())
    // Counted from what was ASKED FOR. The response may legitimately carry
    // fewer cards (an incident whose deliveries were deleted concurrently has
    // none left to render from) while every one of them was still mutated and
    // audited, so counting the response would under-report the decision.
    expect(toastSuccess).toHaveBeenCalledWith('Acknowledged 2 incidents.')
  })

  it('names how many are about to go quiet, and sends muted_until: null explicitly', async () => {
    const { bulkBodies } = mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_SECOND }))

    // The bar's mute is a DISCLOSURE, like the card's: a control labelled just
    // "Mute" that silently posts seven days is what was removed, and
    // it would be worse here where one click covers a screenful.
    fireEvent.click(screen.getByRole('button', { name: 'Mute 2 selected incidents' }))
    for (const label of ['1h', '24h', '7d']) {
      expect(
        screen.getByRole('button', { name: `Mute 2 selected incidents for ${label}` }),
      ).toBeInTheDocument()
    }
    // The open-ended choice IS offered here, and that is the scope rule
    // `mutePresets` documents rather than an oversight: these are INCIDENTS, and
    // a NULL `muted_until` on an incident is a mute that never lapses — the same
    // NULL on an alert rule means not muted at all.
    fireEvent.click(
      screen.getByRole('button', { name: 'Mute 2 selected incidents until unmuted' }),
    )

    const dialog = await screen.findByRole('alertdialog')
    // The fact a bulk mute adds, and the one the single-incident confirmation
    // has never had to state: HOW MANY are about to be silenced.
    expect(within(dialog).getByText(/Silences 2 incidents at once/)).toBeInTheDocument()
    expect(within(dialog).getByText(/until you unmute it/i)).toBeInTheDocument()
    expect(within(dialog).queryByText(/Invalid Date/)).toBeNull()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Mute' }))

    await waitFor(() => expect(bulkBodies).toHaveLength(1))
    // `null`, and the KEY IS PRESENT. An `action === 'mute' && mutedUntil`
    // spread drops it for exactly this choice, posting a request that says
    // nothing about how long the silence lasts — for the furthest-reaching
    // request this page can send.
    expect(bulkBodies[0]).toEqual({
      correlation_group_ids: ['grp-1', 'grp-2'],
      action: 'mute',
      muted_until: null,
    })
    expect('muted_until' in at(bulkBodies, 0)).toBe(true)
    expect(toastSuccess).toHaveBeenCalledWith(
      'Muted 2 incidents — no end date. They stay quiet until you unmute them.',
    )
  })

  it('lets the confirmation stop a bulk mute without sending anything', async () => {
    const { bulkBodies } = mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('button', { name: 'Mute 1 selected incident' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mute 1 selected incident for 24h' }))

    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))

    expect(bulkBodies).toHaveLength(0)
    // Backing out is not the same as changing your mind about the selection:
    // the boxes stay ticked so a different duration is one click away.
    expect(screen.getByRole('region', { name: BULK_BAR })).toHaveTextContent('1 selected')
  })

  it('drops a selection the list has stopped showing, and does not resurrect it', async () => {
    mockInboxWithBulk([
      makeInboxGroup(),
      makeInboxGroup({
        ...OTHER_GROUP,
        status: 'muted',
        muted: true,
        muted_until: '2026-08-19T10:00:00Z',
      }),
    ])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    expect(screen.getByRole('region', { name: BULK_BAR })).toHaveTextContent('1 selected')

    // The open incident is not in the Muted list. Keeping its id would leave a
    // bar reading "1 selected" over a list that does not contain it — and the
    // cheapest button on that bar silences alerting for a whole scope.
    await pickInboxStatus('Muted')
    await waitFor(() => expect(screen.queryByRole('region', { name: BULK_BAR })).toBeNull())

    // …and it does not come back when the row does. A selection that survives a
    // round trip through a filter is a selection the operator has forgotten
    // making.
    await pickInboxStatus('Any')
    expect(await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: BULK_BAR })).toBeNull()
    expect(screen.getByRole('checkbox', { name: SELECT_FIRST })).not.toBeChecked()
  })

  it('offers a viewer neither a checkbox nor a bar', async () => {
    mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection('viewer')

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    // The bulk route is editor-only server-side like every other inbox write,
    // so a viewer must not be able to assemble a batch they cannot spend.
    //
    // What this pins is the OUTCOME — a viewer sees neither affordance — and not
    // which of the two guards produces it: with no checkbox there is no
    // selection, and the bar renders nothing at zero selection whether or not it
    // is wrapped in `canWrite &&`. The test below is the one that holds the
    // wrapper itself.
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    expect(screen.queryByRole('region', { name: BULK_BAR })).toBeNull()
  })

  it('takes the bar away from a session demoted while a selection is live', async () => {
    mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    const { setRole } = renderInboxSection('member')

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    expect(screen.getByRole('region', { name: BULK_BAR })).toHaveTextContent('1 selected')

    // `refresh()` can rewrite the session mid-visit, and the selection is page
    // state that knows nothing about roles: it is still one incident long after
    // the demotion, because the ids are pruned against what the LIST holds and
    // the list did not change. So this is the one moment where the bar's
    // `canWrite &&` wrapper is load-bearing on its own — with the wrapper gone,
    // a non-empty selection keeps a fully enabled bar in front of a viewer whose
    // every button round-trips to a 403.
    setRole('viewer')

    expect(screen.queryByRole('region', { name: BULK_BAR })).toBeNull()
    // The checkboxes go with it, so the selection cannot be rebuilt either.
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    // …and the queue itself is still on screen: this is a write gate, not a
    // curtain over the incidents.
    expect(screen.getByText('Showing 2 of 2 · last 30 days + still silenced')).toBeInTheDocument()
  })

  it('gives the whole batch one shared note', async () => {
    // The half of "select a group and give it one comment" that was missing.
    // The server has accepted a note on this route since it shipped; the bar had
    // no field for one, so the only way to say why twelve incidents were handled
    // together was to type the same sentence twelve times.
    const { bulkBodies } = mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_SECOND }))

    fireEvent.click(screen.getByRole('button', { name: 'Add a note to 2 selected incidents' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Note on 2 selected incidents' }), {
      target: { value: 'one bad deploy, all of it' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save this note on 2 selected incidents' }))

    await waitFor(() => expect(bulkBodies).toHaveLength(1))
    expect(bulkBodies[0]).toEqual({
      correlation_group_ids: ['grp-1', 'grp-2'],
      action: 'note',
      note: 'one bad deploy, all of it',
    })
    expect(toastSuccess).toHaveBeenCalledWith('Note saved on 2 incidents.')
  })

  it('carries that note on the action instead, in the same request', async () => {
    // "Give them a common comment AND mute them" was one ask, and it should cost
    // one round trip. The note is attached in the bar's `run`, so this holds for
    // every verb rather than for the ones a later edit remembers to wire.
    const { bulkBodies } = mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_SECOND }))

    fireEvent.click(screen.getByRole('button', { name: 'Add a note to 2 selected incidents' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Note on 2 selected incidents' }), {
      target: { value: 'known bad release, rolling back' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge 2 selected incidents' }))

    await waitFor(() => expect(bulkBodies).toHaveLength(1))
    expect(bulkBodies[0]).toEqual({
      correlation_group_ids: ['grp-1', 'grp-2'],
      action: 'acknowledge',
      note: 'known bad release, rolling back',
    })
  })

  it('does not refetch the queue for a note, and still does for a status change', async () => {
    // The batch `onSettled` used to invalidate unconditionally, on the argument
    // that "the bar offers only actions that move status". Adding a note made
    // that false, and this is where it costs the most: a note-only batch moves
    // no status on up to 200 incidents, so invalidating would refetch every
    // loaded page of an accumulating list to arrive at cards `onSuccess` has
    // already written.
    //
    // Both halves matter. Asserting only that the count held still would pass
    // just as happily against a page that never invalidates for anything.
    const { listFetches } = mockInboxWithBulk([makeInboxGroup(), makeInboxGroup(OTHER_GROUP)])
    renderInboxSection()

    await screen.findByText('Showing 2 of 2 · last 30 days + still silenced')
    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('button', { name: 'Add a note to 1 selected incident' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Note on 1 selected incident' }), {
      target: { value: 'watching it' },
    })
    const afterLoad = listFetches.count

    fireEvent.click(screen.getByRole('button', { name: 'Save this note on 1 selected incident' }))
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('Note saved on 1 incident.'))
    expect(listFetches.count).toBe(afterLoad)

    fireEvent.click(screen.getByRole('checkbox', { name: SELECT_FIRST }))
    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge 1 selected incident' }))
    await waitFor(() => expect(listFetches.count).toBeGreaterThan(afterLoad))
  })
})
