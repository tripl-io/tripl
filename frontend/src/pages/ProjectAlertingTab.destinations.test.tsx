import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { focusManager } from '@tanstack/react-query'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { at } from '@/test/at'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'
import {
  jsonResponse,
  makeDestination,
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

describe('ProjectAlertingTab — Add Email destination', () => {
  it('renders the subject template placeholder as a clean token example (no escape artifact)', async () => {
    mockAlertingFetch()
    renderTab()

    await openManualSetup()
    fireEvent.click(await screen.findByRole('button', { name: 'Email' }))

    const subjectInput = await screen.findByPlaceholderText('e.g. [${project_name}] ${rule_name}')
    // The placeholder must match the token syntax shown in the helper text below,
    // with no leaked template-escape characters (the `${'$'}` artifact).
    expect(subjectInput).toBeInTheDocument()
    const placeholder = subjectInput.getAttribute('placeholder') ?? ''
    expect(placeholder).not.toContain("'$'")
    expect(placeholder).toContain('${project_name}')
    expect(placeholder).toContain('${rule_name}')
  })
})

describe('ProjectAlertingTab — the destination confirm states the cascade', () => {
  it('names the deliveries and incidents in the DIALOG, not only in a title', async () => {
    // The dialog is the control that actually gates the cascade, and it read
    // `Delete "Main Slack" and all its alert rules?` — naming none of the
    // deliveries, incidents, notes or mutes that ON DELETE CASCADE takes with
    // them. The one place stating them was a `title` on the button behind it,
    // which is invisible on touch and invisible once this dialog is open.
    mockAlertingFetch([
      makeDestination({ delivery_count: 115, incident_count: 57, rules: [makeRule()] }),
    ])
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Delete destination Main Slack' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(
      within(dialog).getByText(
        /Delete "Main Slack" and all its alert rules\? This also deletes 115 deliveries and 57 incidents built from them, including any notes and mutes on those incidents\. It cannot be undone\./,
      ),
    ).toBeInTheDocument()
  })

  it('says plainly that a destination which never delivered loses no history', async () => {
    mockAlertingFetch([
      makeDestination({ delivery_count: 0, incident_count: 0, rules: [makeRule()] }),
    ])
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Delete destination Main Slack' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(
      within(dialog).getByText(/It has never delivered, so no history is lost\./),
    ).toBeInTheDocument()
  })
})

describe('ProjectAlertingTab — the destination dialog (#197)', () => {
  interface Write { method: string; url: string; body: Record<string, unknown> }

  /**
   * Destinations that start as given and record every write. `refuse` answers
   * the next write with a FastAPI 422 carrying one field error.
   */
  function mockDestinationWrites(
    destinations: unknown[],
    {
      isDemo = false,
      refuse = null as null | { loc: (string | number)[]; msg: string },
      failList = false,
      // Answer the first N list reads, then fail every later one: a refetch
      // that fails while the page already shows the list.
      failListAfter = null as null | number,
    } = {},
  ) {
    const writes: Write[] = []
    let pendingRefusal = refuse
    let listReads = 0
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      if (url.includes('/alert-destinations') && (method === 'POST' || method === 'PATCH')) {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>
        writes.push({ method, url, body })
        if (pendingRefusal) {
          const detail = [{ ...pendingRefusal, type: 'value_error' }]
          pendingRefusal = null
          return new Response(JSON.stringify({ detail }), {
            status: 422,
            headers: { 'Content-Type': 'application/json' },
          })
        }
        return jsonResponse(makeDestination({ id: 'dest-new', name: String(body.name), rules: [] }))
      }
      if (/\/projects\/[^/]+$/.test(url)) {
        return jsonResponse({ id: 'proj-1', slug: 'demo', name: 'Demo', is_demo: isDemo, timezone: 'UTC' })
      }
      if (url.includes('/alert-destinations')) {
        listReads += 1
        if (failList || (failListAfter !== null && listReads > failListAfter)) {
          return new Response(JSON.stringify({ detail: 'Database unavailable' }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          })
        }
        return jsonResponse(destinations)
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
    return writes
  }

  const configured = () => [makeDestination({ rules: [makeRule()] })]

  /** Open "New destination" → `label`, name it, fill `fields` by label, and Create. */
  async function createFromDestinations(label: string, fields: Record<string, string>) {
    await openAddDestinationMenu()
    fireEvent.click(await screen.findByRole('menuitem', { name: label }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: `My ${label}` } })
    for (const [field, value] of Object.entries(fields)) {
      fireEvent.change(within(dialog).getByLabelText(field), { target: { value } })
    }
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create destination' }))
  }

  const CHANNELS: [string, string, Record<string, string>, Record<string, unknown>][] = [
    ['Slack', 'slack', { 'Webhook URL': 'https://hooks.slack.com/services/T/B/X' }, {
      webhook_url: 'https://hooks.slack.com/services/T/B/X',
      weekly_digest_enabled: true,
    }],
    ['Webhook', 'webhook', { 'Target URL': 'https://example.com/hook' }, {
      target_url: 'https://example.com/hook',
    }],
    ['Email', 'email', { Recipients: 'a@example.com' }, { email_recipients: 'a@example.com', weekly_digest_enabled: true }],
    ['Jira', 'jira', {
      'Base URL': 'https://acme.atlassian.net',
      'Auth email': 'a@example.com',
      'API token': 'tok',
      'Project key': 'eng',
    }, {
      jira_base_url: 'https://acme.atlassian.net',
      jira_auth_email: 'a@example.com',
      jira_api_token: 'tok',
      jira_project_key: 'ENG',
      jira_issue_type: 'Task',
    }],
    ['Linear', 'linear', { 'API key': 'lin_api_x', 'Team ID': 'TEAM' }, {
      linear_api_key: 'lin_api_x',
      linear_team_id: 'TEAM',
    }],
  ]

  it.each(CHANNELS)('creates a %s destination with only its own fields — no chat_id', async (label, type, fields, expected) => {
    const writes = mockDestinationWrites(configured())
    renderTab('destinations')

    await createFromDestinations(label, fields)

    await waitFor(() => expect(writes).toHaveLength(1))
    expect(at(writes, 0).body).toEqual({
      type,
      name: `My ${label}`,
      enabled: true,
      delivery_schedule_cron: null,
      ...expected,
    })
    expect(at(writes, 0).body).not.toHaveProperty('chat_id')
  })

  it('stays on Destinations and says so when a project that has rules adds a channel', async () => {
    mockDestinationWrites(configured())
    renderTab('destinations')

    await createFromDestinations('Slack', { 'Webhook URL': 'https://hooks.slack.com/services/T/B/X' })

    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('Destination "My Slack" created'))
    expect(screen.getByRole('tab', { name: 'Destinations' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByText('New alert rule')).toBeNull()
  })

  it('attaches a server error to the field it names, in words', async () => {
    mockDestinationWrites(configured(), {
      refuse: { loc: ['body', 'webhook_url'], msg: 'Value error, Slack webhook URL must start with https://hooks.slack.com/' },
    })
    renderTab('destinations')

    await createFromDestinations('Slack', { 'Webhook URL': 'https://hooks.slack.com/services/T/B/X' })

    const input = await screen.findByLabelText('Webhook URL')
    await waitFor(() => expect(input).toHaveAttribute('aria-invalid', 'true'))
    expect(input).toHaveAccessibleDescription('Slack webhook URL must start with https://hooks.slack.com/')
    expect(screen.queryByText(/Value error/)).toBeNull()
    expect(screen.queryByText(/webhook_url/)).toBeNull()
  })

  it('reopens without the previous attempt\'s error', async () => {
    mockDestinationWrites(configured(), { refuse: { loc: ['body'], msg: 'Value error, Destination refused' } })
    renderTab('destinations')

    await createFromDestinations('Email', { Recipients: 'a@example.com' })
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('Destination refused')).toBeInTheDocument()

    // Discarding the typed form asks first; say yes.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    const confirm = await screen.findByRole('alertdialog')
    fireEvent.click(within(confirm).getByRole('button', { name: /Discard/ }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    await openAddDestinationMenu()
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Telegram' }))
    expect(await screen.findByText('New Telegram destination')).toBeInTheDocument()
    expect(screen.queryByText('Destination refused')).toBeNull()
  })

  it('refuses to save a schedule other than the one on screen', async () => {
    const writes = mockDestinationWrites([
      makeDestination({ delivery_schedule_cron: '0 9 * * *', rules: [makeRule()] }),
    ])
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit destination Main Slack' }))
    const dialog = await screen.findByRole('dialog')
    // Emptied, the time is invalid — and the form still holds `0 9 * * *`, the
    // last good cadence, which Save used to store under the visible error.
    fireEvent.change(within(dialog).getByLabelText('Time of day'), { target: { value: '' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/delivery schedule/i)
    expect(writes).toHaveLength(0)
  })

  it('masks every credential, and keeps password managers out of it', async () => {
    mockDestinationWrites(configured())
    renderTab('destinations')

    await openAddDestinationMenu()
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Webhook' }))
    const dialog = await screen.findByRole('dialog')

    const target = within(dialog).getByLabelText('Target URL')
    expect(target).toHaveAttribute('type', 'password')
    expect(target).toHaveAttribute('autocomplete', 'new-password')
    expect(within(dialog).getByLabelText('Secret header value')).toHaveAttribute('autocomplete', 'new-password')

    fireEvent.click(within(dialog).getByRole('button', { name: 'Show Target URL' }))
    expect(target).toHaveAttribute('type', 'text')
    expect(within(dialog).getByLabelText('Name')).toHaveAttribute('maxLength', '255')
  })

  it('asks for the header value a new header name needs', async () => {
    const writes = mockDestinationWrites(configured())
    renderTab('destinations')

    await createFromDestinations('Webhook', {
      'Target URL': 'https://example.com/hook',
      'Secret header name': 'X-Key',
    })

    const value = await screen.findByLabelText('Secret header value')
    expect(value).toHaveAttribute('aria-invalid', 'true')
    expect(writes).toHaveLength(0)
  })

  it('names every missing required field inline instead of a browser bubble', async () => {
    const writes = mockDestinationWrites(configured())
    renderTab('destinations')

    await openAddDestinationMenu()
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Telegram' }))
    const dialog = await screen.findByRole('dialog', { name: 'New Telegram destination' })
    expect(dialog.querySelector('form')).toHaveAttribute('novalidate')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create destination' }))

    for (const label of ['Name', 'Bot token', 'Chat ID']) {
      const input = within(dialog).getByLabelText(label)
      expect(input).toBeRequired()
      expect(input).not.toHaveAttribute('required')
      expect(input).toHaveAttribute('aria-invalid', 'true')
      expect(input).toHaveAccessibleDescription('Required')
    }
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Fill in: Name, Bot token, Chat ID')
    await waitFor(() => expect(within(dialog).getByLabelText('Name')).toHaveFocus())
    expect(writes).toHaveLength(0)
  })

  it('removes a stored webhook header as a pair of nulls', async () => {
    const writes = mockDestinationWrites([
      makeDestination({
        type: 'webhook',
        name: 'Hook',
        webhook_set: false,
        target_url_set: true,
        webhook_header_name: 'Authorization',
        rules: [makeRule()],
      }),
    ])
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit destination Hook' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove secret header' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(writes).toHaveLength(1))
    expect(at(writes, 0).body).toMatchObject({ webhook_header_name: null, webhook_header_value: null })
  })

  it('keeps an edited Jira base URL required, so emptying it is not silently ignored', async () => {
    mockDestinationWrites([
      makeDestination({
        type: 'jira',
        name: 'Jira',
        webhook_set: false,
        jira_base_url: 'https://acme.atlassian.net',
        jira_auth_email: 'a@example.com',
        jira_api_token_set: true,
        jira_project_key: 'ENG',
        jira_issue_type: 'Task',
        rules: [makeRule()],
      }),
    ])
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit destination Jira' }))
    const dialog = await screen.findByRole('dialog')

    expect(within(dialog).getByLabelText('Base URL')).toBeRequired()
    expect(within(dialog).getByLabelText('Project key')).toBeRequired()
    expect(within(dialog).getByLabelText('API token')).not.toBeRequired()
  })

  it('edits a demo local sink as name, switch and schedule, and saves it', async () => {
    const writes = mockDestinationWrites(
      [
        makeDestination({
          id: 'dest-sink',
          type: 'demo_sink',
          name: 'Local demo sink',
          is_local: true,
          webhook_set: false,
          rules: [makeRule({ destination_id: 'dest-sink' })],
        }),
      ],
      { isDemo: true },
    )
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit destination Local demo sink' }))
    const dialog = await screen.findByRole('dialog')

    // A read-only line, not a select: a channel is fixed once saved.
    expect(within(dialog).getByTestId('dest-channel')).toHaveTextContent('Local sink')
    expect(within(dialog).queryByRole('combobox', { name: 'Type' })).toBeNull()
    expect(within(dialog).queryByLabelText('API key')).toBeNull()
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'Sink' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(writes).toHaveLength(1))
    expect(at(writes, 0).body).toEqual({ name: 'Sink', enabled: true, delivery_schedule_cron: null })
  })

  it('lets a demo rename its disabled Slack example, which has no webhook stored', async () => {
    mockDestinationWrites(
      [makeDestination({ enabled: false, name: 'Slack example', webhook_set: false, rules: [] })],
      { isDemo: true },
    )
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit destination Slack example' }))
    const dialog = await screen.findByRole('dialog')

    expect(within(dialog).getByLabelText('Webhook URL')).not.toBeRequired()
  })

  it('shows a failed destinations list as an error, not as "No alert destinations"', async () => {
    mockDestinationWrites([], { failList: true })
    renderTab('destinations')

    expect(await screen.findByText('Could not load alert destinations')).toBeInTheDocument()
    expect(screen.queryByText('No alert destinations')).toBeNull()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
  })

  it('does not tell Monitors there are no rules when the list failed', async () => {
    mockDestinationWrites([], { failList: true })
    renderTab('monitors')

    expect(await screen.findByText('Could not load alert destinations')).toBeInTheDocument()
    expect(screen.queryByText('No rules yet')).toBeNull()
  })

  it('keeps a loaded list on screen when a refetch of it fails', async () => {
    mockDestinationWrites(configured(), { failListAfter: 1 })
    renderTab('destinations')

    expect(await screen.findByRole('button', { name: 'Edit destination Main Slack' })).toBeInTheDocument()

    // A window refocus refetches the (stale) list, and this one fails. The
    // query is `isError` now, but it still HAS the list.
    try {
      act(() => {
        focusManager.setFocused(false)
        focusManager.setFocused(true)
      })
      expect(await screen.findByText(/Could not refresh alert destinations/)).toBeInTheDocument()
    } finally {
      focusManager.setFocused(undefined)
    }
    expect(screen.getByRole('button', { name: 'Edit destination Main Slack' })).toBeInTheDocument()
    expect(screen.queryByText('Could not load alert destinations')).toBeNull()
  })

  it('offers no channel switch on create, so no channel inherits another\'s error', async () => {
    mockDestinationWrites(configured(), {
      refuse: { loc: ['body', 'webhook_url'], msg: 'Value error, Slack webhook URL must start with https://hooks.slack.com/' },
    })
    renderTab('destinations')

    await createFromDestinations('Slack', { 'Webhook URL': 'https://hooks.slack.com/services/T/B/X' })
    const dialog = await screen.findByRole('dialog')
    await waitFor(() =>
      expect(within(dialog).getByLabelText('Webhook URL')).toHaveAttribute('aria-invalid', 'true'),
    )

    // The button that opened the form chose the channel and the title carries
    // it; the select that used to sit here only offered to wipe the form, and
    // carried the last channel's server error onto the next.
    expect(within(dialog).getByText('New Slack destination')).toBeInTheDocument()
    expect(within(dialog).queryByRole('combobox', { name: 'Type' })).toBeNull()
    expect(within(dialog).queryByTestId('dest-channel')).toBeNull()
  })

  it('announces a cadence the server refused and points the schedule input at it', async () => {
    mockDestinationWrites(
      [makeDestination({ delivery_schedule_cron: '0 9 * * *', rules: [makeRule()] })],
      { refuse: { loc: ['body', 'delivery_schedule_cron'], msg: 'Value error, Invalid cron expression' } },
    )
    renderTab('destinations')

    fireEvent.click(await screen.findByRole('button', { name: 'Edit destination Main Slack' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Check the highlighted fields.')
    const time = within(dialog).getByLabelText('Time of day')
    expect(time).toHaveAttribute('aria-invalid', 'true')
    expect(time).toHaveAccessibleDescription('Invalid cron expression')
  })

  it('names all six channels in the page description', async () => {
    mockDestinationWrites(configured())
    renderTab('destinations')

    expect(
      await screen.findByText(/Slack, Telegram, email, webhooks, Jira, Linear, PagerDuty or Microsoft Teams/),
    ).toBeInTheDocument()
  })
})
