import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { formatDateTime } from '@/lib/datetime'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  jsonResponse,
  makeDelivery,
  makeDestination,
  makeInboxGroup,
  makeRule,
  mockAlertingFetch,
  openAddDestinationMenu,
  openManualSetup,
  renderTab,
} from '@/test/projectAlerting.test-helpers'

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

describe('ProjectAlertingTab — guided setup', () => {
  it('renders a single guided setup instead of three empty boxes when nothing is configured', async () => {
    mockAlertingFetch()
    renderTab()

    // The one guided card replaces the routing-rules / destinations / inbox
    // trio that used to render side by side before any setup.
    expect(await screen.findByText('Set up alerting')).toBeInTheDocument()
    // One primary path: the quick card. The inert "create a destination / add
    // your first rule" steps are gone, and the manual picker waits behind a link.
    expect(screen.getByRole('heading', { name: 'Where should alerts go?' })).toBeInTheDocument()
    expect(screen.queryByText('Create a destination')).toBeNull()
    expect(screen.queryByText('Add your first rule')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Jira' })).toBeNull()

    // The three separate empty boxes are gone.
    expect(screen.queryByText('Routing rules')).toBeNull()
    expect(screen.queryByText('Inbox')).toBeNull()
    expect(screen.queryByText('Signals route to destinations via rules.')).toBeNull()

    // The empty "Delivery log / No deliveries yet." panel that sat under the
    // setup is gone: guided state has zero deliveries by definition.
    expect(screen.queryByText('No deliveries yet.')).toBeNull()

    // ...but every channel type is still addable from the guided flow.
    await openManualSetup()
    for (const label of ['Slack', 'Telegram', 'Webhook', 'Email', 'Jira', 'Linear', 'PagerDuty', 'Microsoft Teams']) {
      expect(screen.getByRole('button', { name: label })).toBeInTheDocument()
    }
    // The picker is step 1 itself, not a row of buttons under the steps.
    expect(screen.getByRole('button', { name: 'Slack' })).toHaveAccessibleDescription('Post to a channel')
  })

  it('explains scans are for event alerts while fact and SQL metric alerts work without one', async () => {
    mockAlertingFetch([], { scanCount: 0 })
    renderTab()

    expect(await screen.findByText('Connect a data source and run a scan')).toBeInTheDocument()
    expect(screen.getByText('No destinations or rules yet')).toBeInTheDocument()
    expect(
      screen.getByText(/Event alerts need a scan\. Fact and SQL metric alerts work without one/),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Go to Scans' })).toHaveAttribute('href', '/p/demo/scans')
    // Without a scan, the one-step quick card stays hidden because its rule excludes metrics.
    expect(screen.queryByRole('heading', { name: 'Where should alerts go?' })).toBeNull()
  })

  it('skips the scan step on a project that has one', async () => {
    mockAlertingFetch([], { scanCount: 2 })
    renderTab()

    expect(await screen.findByText('Set up alerting')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('Connect a data source and run a scan')).toBeNull())
    // With a scan in place, alerting is one step: a channel, and a digest on it.
    expect(screen.getByRole('heading', { name: 'Where should alerts go?' })).toBeInTheDocument()
  })

  it('explains an Inbox that cannot hold anything yet, rather than listing nothing', async () => {
    mockAlertingFetch([makeDestination({ rules: [] })])
    renderTab('inbox')

    // The original defect was an empty Inbox box sitting beside
    // two others before anything could fill it. Sections removed the pile; what
    // has to hold now is that the Inbox says WHY it is empty instead of showing
    // a group list that can never have a row, which reads as "no incidents".
    //
    // Awaited first: guided setup is what renders while `destinations` is still
    // in flight, so asserting its absence before this resolves would be timing,
    // not behaviour.
    expect(
      await screen.findByRole('heading', { name: 'No alert rules yet' }),
    ).toBeInTheDocument()
    expect(screen.queryByText('No correlated alert groups.')).toBeNull()
    // Destinations exist → out of guided setup.
    expect(screen.queryByText('Set up alerting')).toBeNull()
  })

  it('offers the four sections once a destination and rule exist', async () => {
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })])
    renderTab('destinations')

    // Fully configured → the guided card gives way to the real page. It is no
    // longer one scroll holding everything: the sections are tabs, and this one
    // shows the channels.
    expect(
      await screen.findByText('Signals route to destinations via rules.'),
    ).toBeInTheDocument()
    expect(screen.queryByText('Set up alerting')).toBeNull()

    // Rules is the fourth, and it is where the rules went. It was
    // called Monitors until the object was given one name.
    for (const name of ['Inbox', 'Rules', 'Destinations', 'Delivery log']) {
      expect(screen.getByRole('tab', { name })).toBeInTheDocument()
    }
    expect(screen.getByRole('tab', { name: 'Destinations' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
  })

  it('counts one group and one delivery in the singular, not "1 groups" / "1 deliveries"', async () => {
    // Found sweeping for the shape behind "1 scans": both panel
    // subtitles interpolated a bare plural. The very first alert a project ever
    // sends is what puts a 1 in each of them, so the defect greeted every
    // operator exactly once — on the delivery they were watching for.
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], {
      inbox: [makeInboxGroup()],
      deliveries: [makeDelivery()],
    })
    renderTab('inbox')

    // The Inbox subtitle no longer counts groups: it states how much of the
    // queue is on screen against the server total, because printing 57 above a
    // list of 20 with no control of any kind is what made 37 incidents
    // unreachable.
    expect(await screen.findByText('Showing 1 of 1 · last 30 days + still silenced')).toBeInTheDocument()

    // The two subtitles now live on different tabs, so checking both means
    // switching — which is also the cheapest proof the strip works.
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Delivery log' }))
    expect(await screen.findByText('1 delivery')).toBeInTheDocument()
    expect(screen.queryByText('1 deliveries')).toBeNull()

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Inbox' }))
    // The group ROW, eight lines under the subtitle the sweep fixed. Scoping
    // that sweep to Panel/SurfPanel subtitles left this one rendering "1 items"
    // directly beneath a correct "1 group" — both counts describe the same
    // group, so the disagreement is visible in a single glance.
    expect(await screen.findByText('1 item')).toBeInTheDocument()
    expect(screen.queryByText('1 items')).toBeNull()
  })

  it('carries the server\'s shortened window through to the subtitle', async () => {
    // The page merges its inbox pages by hand, so the flag can be honest on the
    // wire and still never reach the component that says it. Asserted here and
    // not only in AlertingInbox.test.tsx for that reason: dropping the key from
    // the merge is a silent regression every component test would still pass.
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], {
      inbox: [makeInboxGroup()],
      windowTruncatedAt: '2026-08-09T04:30:00Z',
    })
    renderTab('inbox')

    const start = formatDateTime('2026-08-09T04:30:00Z')
    expect(
      await screen.findByText(`Showing 1 of 1 · since ${start} + still silenced`),
    ).toBeInTheDocument()
  })
})

describe('ProjectAlertingTab — guided setup lands step 2 on step 3', () => {
  /** A destinations list that starts empty and holds what the POST creates. */
  function mockCreatableDestinations() {
    const created: Record<string, unknown>[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      if (url.includes('/alert-destinations') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { name: string }
        const destination = makeDestination({ id: 'dest-new', name: String(body.name), rules: [] })
        created.push(destination)
        return jsonResponse(destination)
      }
      if (url.includes('/alert-destinations')) return jsonResponse(created)
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: false })
      }
      if (url.includes('/alert-deliveries')) return jsonResponse({ items: [], total: 0 })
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
    return created
  }

  /** Steps 1 and 2 of the checklist: pick Slack, fill it in, Create. */
  async function finishStepTwo() {
    await openManualSetup()
    fireEvent.click(await screen.findByRole('button', { name: 'Slack' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ops Slack' } })
    fireEvent.change(screen.getByLabelText('Webhook URL'), {
      target: { value: 'https://hooks.slack.com/services/T/B/X' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create destination' }))
  }

  it('switches to Monitors and opens the rule form on the new destination', async () => {
    // Finishing step 2 used to flip `hasDestinations`, which took the checklist
    // off screen and dropped the reader on the default Inbox section reading
    // "No rules yet, so nothing can raise an incident" — with the destination
    // they had just made on a tab they were not on.
    mockCreatableDestinations()
    renderTab()

    await finishStepTwo()

    expect(await screen.findByText('New alert rule')).toBeInTheDocument()
    // `hidden: true`, because the open modal marks the rest of the page
    // aria-hidden: the tab strip is still THERE and still selected, it is just
    // not in the accessibility tree while a dialog is trapping focus.
    expect(
      screen.getByRole('tab', { name: 'Rules', hidden: true }),
    ).toHaveAttribute('aria-selected', 'true')
    // The new destination is the one the form is prefilled for — named on the
    // picker the form grew when it left the destination card. The
    // checklist promised "a rule prefilled on the new destination", and this is
    // the field that now carries that promise.
    expect(
      screen.getByRole('combobox', { name: 'Destination', hidden: true }),
    ).toHaveTextContent('Ops Slack')
    // Step 2 says it worked, and step 3 opens named and marked.
    expect(toastSuccess).toHaveBeenCalledWith(
      'Destination "Ops Slack" created — now choose what should alert',
    )
    expect(screen.getByLabelText('Name', { selector: 'input#rule-name' })).toHaveValue('Alerts to Ops Slack')
    expect(screen.getByText('Step 3 of 3')).toBeInTheDocument()
  })

  it('asks before Escape drops an edited rule draft, and keeps it on Cancel', async () => {
    mockCreatableDestinations()
    renderTab()

    await finishStepTwo()
    await screen.findByText('New alert rule')
    const ruleDialog = screen.getByRole('dialog')
    fireEvent.change(within(ruleDialog).getByLabelText('Name'), {
      target: { value: 'Checkout drops' },
    })

    fireEvent.keyDown(ruleDialog, { key: 'Escape' })
    const confirm = await screen.findByRole('alertdialog', { name: 'Leave without saving?' })
    fireEvent.click(within(confirm).getByRole('button', { name: 'Keep editing' }))

    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(screen.getByText('New alert rule')).toBeInTheDocument()
    expect(within(screen.getByRole('dialog')).getByLabelText('Name')).toHaveValue('Checkout drops')
  })

  it('does not re-open the form the reader closed, on this render or the next visit', async () => {
    mockCreatableDestinations()
    renderTab()

    await finishStepTwo()
    // Wait for the rule form, then cancel THAT one. Clicking the first "Cancel"
    // on screen right after Create cancels the still-open destination dialog —
    // the create mutation has not resolved yet, so the rule form does not exist
    // and the assertion below passes for the wrong reason.
    await screen.findByText('New alert rule')
    fireEvent.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }),
    )
    expect(screen.queryByText('New alert rule')).toBeNull()

    // The section unmounts when the reader leaves it, so the instruction has to
    // have been cleared on the page — a prop left set would open the form again
    // here.
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Inbox' }))
    fireEvent.mouseDown(await screen.findByRole('tab', { name: 'Destinations' }))

    expect(await screen.findByText('Ops Slack')).toBeInTheDocument()
    expect(screen.queryByText('New alert rule')).toBeNull()
  })
})

describe('ProjectAlertingTab — the tab strip honours the contract it declares', () => {
  const configured = () => mockAlertingFetch([makeDestination({ rules: [makeRule()] })])

  it('attaches the section body to the tab that names it', async () => {
    // role="tab" and aria-selected, with no id, no aria-controls and no
    // role="tabpanel" anywhere, announced a widget with no panels attached.
    configured()
    renderTab('destinations')

    const tab = await screen.findByRole('tab', { name: 'Destinations' })
    const panel = screen.getByRole('tabpanel')
    expect(tab.id).toBeTruthy()
    expect(tab).toHaveAttribute('aria-controls', panel.id)
    expect(panel).toHaveAttribute('aria-labelledby', tab.id)
    // The three unmounted sections must not claim a panel that is not in the
    // document — a dangling aria-controls is a broken reference, not a hint.
    expect(screen.getByRole('tab', { name: 'Inbox' })).not.toHaveAttribute('aria-controls')
    expect(screen.getByRole('tab', { name: 'Rules' })).not.toHaveAttribute('aria-controls')
  })

  it('keeps one Tab stop for the whole strip', async () => {
    configured()
    renderTab('inbox')

    // Radix roving focus: every tab is out of the Tab order, and the strip
    // hands focus to the selected one; once it holds focus it is the stop.
    const inbox = await screen.findByRole('tab', { name: 'Inbox' })
    for (const name of ['Inbox', 'Rules', 'Destinations', 'Delivery log']) {
      expect(screen.getByRole('tab', { name })).toHaveAttribute('tabindex', '-1')
    }
    // Radix's roving group records the focused tab in state: focus inside act.
    act(() => inbox.focus())
    await waitFor(() => expect(inbox).toHaveAttribute('tabindex', '0'))
    for (const name of ['Rules', 'Destinations', 'Delivery log']) {
      expect(screen.getByRole('tab', { name })).toHaveAttribute('tabindex', '-1')
    }
  })

  it('moves the selection with ArrowRight/ArrowLeft, wrapping at both ends', async () => {
    configured()
    renderTab('inbox')

    // The strip is `ui/Tabs` now: Radix moves focus on the next tick,
    // and selection follows focus, so each step is awaited.
    const inbox = await screen.findByRole('tab', { name: 'Inbox' })
    // Radix's roving group records the focused tab in state: focus inside act.
    act(() => inbox.focus())
    fireEvent.keyDown(inbox, { key: 'ArrowRight' })

    // Focus travels with the selection, or the next arrow press starts from the
    // button the reader left.
    await waitFor(() => {
      const monitors = screen.getByRole('tab', { name: 'Rules' })
      expect(monitors).toHaveAttribute('aria-selected', 'true')
      expect(monitors).toHaveFocus()
    })

    fireEvent.keyDown(screen.getByRole('tab', { name: 'Rules' }), { key: 'ArrowLeft' })
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Inbox' })).toHaveAttribute('aria-selected', 'true'),
    )

    // The strip is a ring: left from the first lands on the last.
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Inbox' }), { key: 'ArrowLeft' })
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Delivery log' })).toHaveAttribute('aria-selected', 'true'),
    )
  })

  it('jumps to the first and last section with Home and End', async () => {
    configured()
    renderTab('destinations')

    const destinations = await screen.findByRole('tab', { name: 'Destinations' })
    act(() => destinations.focus())
    fireEvent.keyDown(destinations, { key: 'End' })

    await waitFor(() => {
      const audit = screen.getByRole('tab', { name: 'Delivery log' })
      expect(audit).toHaveAttribute('aria-selected', 'true')
      expect(audit).toHaveFocus()
    })

    fireEvent.keyDown(screen.getByRole('tab', { name: 'Delivery log' }), { key: 'Home' })
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Inbox' })).toHaveAttribute('aria-selected', 'true'),
    )
  })

  it('leaves keys it does not own alone', async () => {
    configured()
    renderTab('inbox')

    const inbox = await screen.findByRole('tab', { name: 'Inbox' })
    fireEvent.keyDown(inbox, { key: 'ArrowDown' })

    expect(inbox).toHaveAttribute('aria-selected', 'true')
  })
})

describe('ProjectAlertingTab — viewer role', () => {
  // The backend rejects every mutation on this page with 403 "Editor role
  // required" (deps.py), and the page used to offer all of them anyway.
  const configured = () =>
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], {
      inbox: [makeInboxGroup()],
      deliveries: [makeDelivery({ status: 'failed', error_message: 'Forbidden' })],
    })

  it('leaves the Inbox readable and unactionable', async () => {
    configured()
    renderTab('inbox', 'viewer')

    // The incident is fully legible…
    expect(await screen.findByText('payment_failed')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /what was sent/ })).toBeEnabled()
    // …and not one of the five actions is on the card.
    for (const name of [/^Acknowledge /, /^Resolve /, /^Mute /, /^Reopen /, /false positive$/]) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
    expect(screen.queryByRole('button', { name: 'Add note' })).toBeNull()
  })

  it('leaves Destinations readable and unactionable', async () => {
    configured()
    renderTab('destinations', 'viewer')

    // Configuration is still fully on screen — a viewer's job here is to check
    // what is wired up, not to change it. Awaited, not read synchronously: the
    // section heading is static, so finding it proves nothing about the query.
    expect((await screen.findAllByText('Main Slack')).length).toBeGreaterThan(0)

    for (const name of [
      'Send a test message through Main Slack',
      'Edit destination Main Slack',
      'Delete destination Main Slack',
    ]) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
    expect(screen.queryByRole('switch', { name: 'Toggle Main Slack' })).toBeNull()
    // The "add another channel" row goes with them: six buttons under an
    // invitation, all of which answer 403.
    expect(screen.queryByRole('button', { name: 'Telegram' })).toBeNull()
  })

  it('leaves Monitors readable and unactionable', async () => {
    configured()
    renderTab('monitors', 'viewer')

    // The rules and their settings stay legible — including the labelled pairs
    // behind the row expansion, which is not a write control.
    expect(await screen.findByRole('link', { name: 'payment_failed spike' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Show settings for/ }))
    expect(screen.getByText('Cooldown')).toBeInTheDocument()

    for (const name of [
      'New rule',
      'Edit rule payment_failed spike',
      // Mute and Delete live behind this menu.
      'More actions for payment_failed spike',
      'Delete rule payment_failed spike',
      'Mute payment_failed spike',
    ]) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
    expect(screen.queryByRole('switch', { name: 'Toggle payment_failed spike' })).toBeNull()
  })

  it('leaves the delivery log readable and unretryable', async () => {
    configured()
    renderTab('audit', 'viewer')

    expect((await screen.findAllByText('Main Slack')).length).toBeGreaterThan(0)
    expect(screen.getByRole('combobox', { name: /^Status filter/ })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Retry delivery' })).toBeNull()
  })

  it('gives an editor every one of them back', async () => {
    configured()
    const { unmount } = renderTab('destinations', 'member')

    expect(await screen.findByRole('button', { name: 'Edit destination Main Slack' })).toBeEnabled()
    expect(screen.queryByText(/you have the viewer role in this project/i)).toBeNull()
    unmount()

    configured()
    renderTab('monitors', 'member')
    expect(await screen.findByRole('switch', { name: 'Toggle payment_failed spike' })).toBeEnabled()
    expect(screen.getByRole('button', { name: /New rule/ })).toBeEnabled()
    expect(screen.queryByText(/you have the viewer role in this project/i)).toBeNull()
  })

  it('offers guided setup as an explanation, not as six dead buttons', async () => {
    mockAlertingFetch()
    renderTab(undefined, 'viewer')

    expect(await screen.findByText('Set up alerting')).toBeInTheDocument()
    // The quick card stays as an explanation, with owner instructions, for
    // someone who cannot yet be shown any alerting at all.
    expect(screen.getByRole('heading', { name: 'Where should alerts go?' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Set it up manually' })).toBeNull()
    expect(screen.getByText(/the first destination is created by an editor or owner/))
      .toBeInTheDocument()
    for (const label of ['Slack', 'Telegram', 'Webhook', 'Email', 'Jira', 'Linear', 'PagerDuty', 'Microsoft Teams']) {
      expect(screen.queryByRole('button', { name: label })).toBeNull()
    }
  })
})

describe('ProjectAlertingTab — demo projects are zero-egress', () => {
  it('offers no external channel to add, and says why', async () => {
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], { isDemo: true })
    renderTab('destinations')

    expect(await screen.findByText(/never sent to Slack/i)).toBeInTheDocument()

    // The API refuses every external destination on a demo project, so the tab
    // must not offer one — a button here would only walk into a rejection.
    for (const label of ['Slack', 'Telegram', 'Webhook', 'Email', 'Jira', 'Linear', 'PagerDuty', 'Microsoft Teams']) {
      expect(screen.queryByRole('button', { name: label })).toBeNull()
    }
    expect(screen.queryByRole('button', { name: /New destination/ })).toBeNull()
  })

  it('renders the local sink card, badged as sending nothing', async () => {
    // The sink is not one of the six addable channels, so it used to fall through
    // the per-channel grouping entirely: a demo's Destinations panel showed only
    // the disabled Slack example, while the destination that actually receives
    // the seeded deliveries was invisible — even though its rules did appear
    // under Routing rules.
    mockAlertingFetch(
      [
        makeDestination({
          id: 'dest-sink',
          type: 'demo_sink',
          name: 'Local demo sink',
          is_local: true,
          webhook_set: false,
          rules: [makeRule({ destination_id: 'dest-sink' })],
        }),
        makeDestination({ enabled: false, name: 'Slack (disabled example)' }),
      ],
      { isDemo: true },
    )
    renderTab('destinations')

    expect(await screen.findByText('Local demo sink')).toBeInTheDocument()
    expect(screen.getByText('Local sink')).toBeInTheDocument()
    expect(screen.getByText(/nothing is sent/i)).toBeInTheDocument()
  })

  it('still offers every channel on a real project', async () => {
    mockAlertingFetch([makeDestination({ rules: [makeRule()] })], { isDemo: false })
    renderTab('destinations')

    await openAddDestinationMenu()
    for (const label of ['Slack', 'Telegram', 'Webhook', 'Email', 'Jira', 'Linear', 'PagerDuty', 'Microsoft Teams']) {
      expect(screen.getByRole('menuitem', { name: label })).toBeInTheDocument()
    }
    // One entry point: no second row of channel buttons under the list.
    expect(screen.queryByText('Add another channel')).toBeNull()
    expect(screen.queryByText(/never sent to Slack/i)).toBeNull()
  })
})
