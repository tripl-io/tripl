import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useState } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { api, ApiError } from '@/api/client'
import type { AlertDestination } from '@/types'

import { defaultRuleForm, type RuleFormState } from './constants'
import { RuleEditorDialog } from './RuleEditorDialog'

const COOLDOWN_LABEL = /re-alert the same scope for/

function makeDestination(overrides: Partial<AlertDestination> = {}): AlertDestination {
  return {
    id: 'dest-1',
    project_id: 'proj-1',
    type: 'telegram',
    name: 'TG',
    held_count: 0,
    project_timezone: 'UTC',
    enabled: true,
    webhook_set: false,
    bot_token_set: true,
    chat_id: '-100',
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
    weekly_digest_enabled: true,
    plan_changes_enabled: false,
    is_local: false,
    delivery_count: 0,
    incident_count: 0,
    rules: [],
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    ...overrides,
  }
}

/**
 * The dialog with its form state held the way MonitorsSection holds it, so
 * what is asserted is what the section would send.
 */
function Harness({
  initial = { ...defaultRuleForm(), name: 'Checkout drops' },
  onSubmit,
  error = null,
  destinationId: initialDestinationId = 'dest-1',
  destinations = [makeDestination()],
  guidedStep = false,
}: {
  initial?: RuleFormState
  onSubmit: (form: RuleFormState) => void
  error?: unknown
  destinationId?: string
  destinations?: AlertDestination[]
  guidedStep?: boolean
}) {
  const [ruleForm, setRuleForm] = useState(initial)
  const [destinationId, setDestinationId] = useState(initialDestinationId)
  return (
    <RuleEditorDialog
      open
      onClose={() => {}}
      slug="demo"
      destinations={destinations}
      destinationId={destinationId}
      onDestinationIdChange={setDestinationId}
      guidedStep={guidedStep}
      isEditing={false}
      ruleForm={ruleForm}
      setRuleForm={setRuleForm}
      eventTypes={[]}
      scans={[]}
      onSubmit={() => onSubmit(ruleForm)}
      isPending={false}
      isError={error !== null}
      error={error}
    />
  )
}

function renderDialog(props: Parameters<typeof Harness>[0]) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <Harness {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('RuleEditorDialog — numbers can be cleared and are checked', () => {
  it('lets the cooldown be emptied instead of snapping it to 0, and refuses to save it', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    const cooldown = screen.getByLabelText(COOLDOWN_LABEL)
    fireEvent.change(cooldown, { target: { value: '' } })
    expect(cooldown).toHaveValue(null)

    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))

    expect(onSubmit).not.toHaveBeenCalled()
    expect(cooldown).toHaveAttribute('aria-invalid', 'true')
    expect(cooldown).toHaveAccessibleDescription(/Enter a number/)
  })

  it('requires hourly confirmation only when selected', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })
    const confirmation = screen.getByRole('checkbox', { name: 'Confirm noisy hourly counts' })
    expect(confirmation).not.toBeChecked()
    fireEvent.click(confirmation)
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({ confirm_hourly_anomalies: true })
  })

  it('submits what was typed once it is valid', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    fireEvent.change(screen.getByLabelText(COOLDOWN_LABEL), { target: { value: '30' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))

    expect(onSubmit).toHaveBeenCalledTimes(1)
    // The default cooldown is a day, shown as "1 days"; 30 of that unit is
    // 30 days in minutes.
    expect(onSubmit.mock.calls[0]![0]).toMatchObject({ cooldown_minutes: String(30 * 1440) })
  })
})

describe('RuleEditorDialog — cooldown in human units', () => {
  it('shows 1440 minutes as 1 day, not as a number to divide', () => {
    renderDialog({ onSubmit: vi.fn() })

    expect(screen.getByLabelText(COOLDOWN_LABEL)).toHaveValue(1)
    expect(screen.getByRole('combobox', { name: 'Cooldown unit' })).toHaveValue('days')
  })

  it('keeps an odd number of minutes in minutes', () => {
    renderDialog({ onSubmit: vi.fn(), initial: { ...defaultRuleForm(), name: 'x', cooldown_minutes: '45' } })

    expect(screen.getByLabelText(COOLDOWN_LABEL)).toHaveValue(45)
    expect(screen.getByRole('combobox', { name: 'Cooldown unit' })).toHaveValue('minutes')
  })

  it('replaces the cooldown with the digest schedule for a destination that sends a digest', () => {
    renderDialog({
      onSubmit: vi.fn(),
      destinations: [makeDestination({ name: 'Morning digest', delivery_schedule_cron: '0 9 * * *' })],
    })

    expect(
      screen.getByText(/Morning digest sends a digest \(Daily at 09:00\), so each incident is/),
    ).toBeInTheDocument()
    // No input for a wait that never happens.
    expect(screen.queryByLabelText(COOLDOWN_LABEL)).toBeNull()
    expect(screen.getByText(/Delivered as a digest: Daily at 09:00\./)).toBeInTheDocument()
  })

  it('keeps the cooldown for a destination that sends immediately', () => {
    renderDialog({ onSubmit: vi.fn() })

    expect(screen.getByLabelText(COOLDOWN_LABEL)).toBeInTheDocument()
    expect(screen.queryByText(/sends a digest/)).toBeNull()
  })
})

describe('RuleEditorDialog — thresholds say what they mean', () => {
  it('starts a new rule at 30%, so a partial drop can alert', () => {
    renderDialog({ onSubmit: vi.fn() })

    expect(screen.getByLabelText('Alert when the change is at least')).toHaveValue(30)
    expect(screen.queryByText(/Drops will only alert when volume falls to zero/)).toBeNull()
  })

  it('warns, without blocking, when a drop rule could only fire at zero volume', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    fireEvent.change(screen.getByLabelText('Alert when the change is at least'), { target: { value: '100' } })

    expect(screen.getByText(/Drops will only alert when volume falls to zero/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })
})

describe('RuleEditorDialog — destination', () => {
  it('keeps Create enabled without a destination and names the missing field on submit', async () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit, destinationId: '' })

    const create = screen.getByRole('button', { name: 'Create rule' })
    expect(create).toBeEnabled()
    fireEvent.click(create)

    expect(onSubmit).not.toHaveBeenCalled()
    expect(screen.getByText('Pick a destination.')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Destination' })).toHaveAttribute('aria-invalid', 'true')
  })
})

describe('RuleEditorDialog — one validation timing', () => {
  it('names an emptied name once the field is left, before any submit', () => {
    renderDialog({ onSubmit: vi.fn(), initial: defaultRuleForm() })

    const name = screen.getByLabelText('Name')
    expect(name).not.toHaveAttribute('aria-invalid')
    fireEvent.blur(name)

    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(name).toHaveAccessibleDescription('Required')
  })

  it('names an emptied cooldown once the field is left', () => {
    renderDialog({ onSubmit: vi.fn() })

    const cooldown = screen.getByLabelText(COOLDOWN_LABEL)
    fireEvent.change(cooldown, { target: { value: '' } })
    fireEvent.blur(cooldown)

    expect(cooldown).toHaveAccessibleDescription(/Enter a number/)
  })
})

describe('RuleEditorDialog — what / when / where', () => {
  it('orders the steps so filters sit with the signals, and hides the templates', () => {
    renderDialog({ onSubmit: vi.fn() })

    const headings = screen.getAllByRole('heading', { level: 3 }).map(heading => heading.textContent)
    expect(headings.slice(0, 3)).toEqual(['1What to watch', '2When', '3Where'])
    // Filters live under "What to watch".
    const what = screen.getByRole('region', { name: /What to watch/ })
    expect(within(what).getByRole('button', { name: /Add filter/ })).toBeInTheDocument()
    // The two template editors are collapsed until asked for.
    expect(screen.queryByRole('combobox', { name: 'Message template' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Customize message/ }))
    expect(screen.getByRole('combobox', { name: 'Message template' })).toBeInTheDocument()
  })

  it('says in one sentence what Create will set up', () => {
    renderDialog({ onSubmit: vi.fn() })

    expect(screen.getByText(/^Sends to TG when .* spike or drop by at least 30%, then waits 1 day/))
      .toBeInTheDocument()
  })

  it('does not ask for a scan on a rule that only watches metrics', () => {
    renderDialog({
      onSubmit: vi.fn(),
      initial: {
        ...defaultRuleForm(),
        name: 'Revenue',
        include_project_total: false,
        include_event_types: false,
        include_events: false,
        include_metrics: true,
      },
    })

    expect(screen.queryByLabelText('Scan')).toBeNull()
    expect(screen.getByText(/not tied to a scan/)).toBeInTheDocument()
  })

  it('says it is the last guided step when opened from guided setup', () => {
    renderDialog({ onSubmit: vi.fn(), guidedStep: true })

    expect(screen.getByText('Step 3 of 3')).toBeInTheDocument()
  })
})

describe('RuleEditorDialog — inline validation instead of browser bubbles', () => {
  it('names an empty rule name under its field and does not submit', async () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit, initial: defaultRuleForm() })

    const name = screen.getByLabelText('Name')
    expect(name).not.toHaveAttribute('required')
    expect(name.closest('form')).toHaveAttribute('novalidate')

    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))

    expect(onSubmit).not.toHaveBeenCalled()
    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(name).toHaveAccessibleDescription('Required')
    // The refused submit moves focus to the first highlighted field.
    await waitFor(() => expect(name).toHaveFocus())
  })

  it('titles the dialog in sentence case', () => {
    renderDialog({ onSubmit: vi.fn() })
    expect(screen.getByRole('dialog', { name: 'New alert rule' })).toBeInTheDocument()
  })
})

describe('RuleEditorDialog — direction', () => {
  it('names the two boxes for what they are, under one legend', () => {
    renderDialog({ onSubmit: vi.fn() })

    const group = screen.getByRole('group', { name: 'Notify on' })
    expect(within(group).getByLabelText('Spikes (up)')).toBeChecked()
    expect(within(group).getByLabelText('Drops (down)')).toBeChecked()
    expect(screen.queryByText('Up only')).toBeNull()
  })

  it('says so as soon as both are unticked, and does not save', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    fireEvent.click(screen.getByLabelText('Spikes (up)'))
    fireEvent.click(screen.getByLabelText('Drops (down)'))

    expect(screen.getByRole('group', { name: 'Notify on' }))
      .toHaveAccessibleDescription(/at least one direction/)
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).not.toHaveBeenCalled()
  })
})

describe('RuleEditorDialog — scopes', () => {
  it('refuses a rule that watches no signal at all', () => {
    const onSubmit = vi.fn()
    renderDialog({
      onSubmit,
      initial: {
        ...defaultRuleForm(),
        name: 'Nothing',
        include_project_total: false,
        include_event_types: false,
        include_events: false,
      },
    })

    expect(screen.getByRole('group', { name: 'Signals' })).toHaveAccessibleDescription(/signal kind/)
    // Two groups, in words a PM knows.
    expect(screen.getByText('Volume changes in')).toBeInTheDocument()
    expect(screen.getByText('Also alert on')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).not.toHaveBeenCalled()
  })
})

describe('RuleEditorDialog — an empty filter row is not dropped', () => {
  it('names the row and refuses to save, instead of saving a broader rule', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    fireEvent.click(screen.getByRole('button', { name: /Add filter/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))

    expect(onSubmit).not.toHaveBeenCalled()
    expect(screen.getByText(/Pick at least one value, or remove this filter/)).toBeInTheDocument()
  })
})

/**
 * The error the real API client throws for a FastAPI 422 with `detail`: the
 * client is where Pydantic's "Value error, " prefix is dropped, once, for every
 * form, so the dialog is fed what it is fed in the app rather than a hand-built
 * `ApiError` that still carries the prefix.
 */
async function rejected422(detail: { loc: (string | number)[]; msg: string; type: string }[]): Promise<ApiError> {
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
    ok: false,
    status: 422,
    statusText: 'Unprocessable Entity',
    headers: new Headers(),
    json: async () => ({ detail }),
  } as unknown as Response)
  const error = await api.post('/projects/demo/alert-rules', {}).catch((caught: unknown) => caught)
  vi.restoreAllMocks()
  expect(error).toBeInstanceOf(ApiError)
  return error as ApiError
}

describe('RuleEditorDialog — server errors sit beside their fields', () => {
  it('attaches a field error to its input, without Pydantic\'s prefix', async () => {
    const error = await rejected422([
      { loc: ['body', 'cooldown_minutes'], msg: 'Value error, too short', type: 'value_error' },
    ])
    renderDialog({ onSubmit: vi.fn(), error })

    const cooldown = screen.getByLabelText(COOLDOWN_LABEL)
    expect(cooldown).toHaveAttribute('aria-invalid', 'true')
    expect(cooldown).toHaveAccessibleDescription('too short')
    expect(screen.queryByText(/Value error/)).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent('Check the highlighted fields.')
  })

  it('prints anything with no field as one plain sentence', async () => {
    // A model-level validator names no field (`loc: ['body']`).
    const error = await rejected422([{ loc: ['body'], msg: 'Value error, Rule limit reached', type: 'value_error' }])
    renderDialog({ onSubmit: vi.fn(), error })

    expect(screen.getByRole('alert')).toHaveTextContent('Rule limit reached')
    expect(screen.queryByText(/Value error/)).toBeNull()
  })
})

describe('RuleEditorDialog — Source freshness toggle (F16, #269)', () => {
  it('offers the toggle beside the other scopes, off by default, and submits it', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    const toggle = screen.getByLabelText('Source freshness')
    expect(toggle).not.toBeChecked()
    fireEvent.click(toggle)
    expect(toggle).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ include_source_freshness: true }))
  })
  it('submits a freshness rule with Drops off, without a warning', () => {
    const onSubmit = vi.fn()
    renderDialog({
      onSubmit,
      initial: { ...defaultRuleForm(), name: 'x', include_source_freshness: true, notify_on_spike: true, notify_on_drop: false },
    })

    expect(screen.queryByText(/only alerts on rules that notify on drops/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })
})

describe('RuleEditorDialog — a rule with no volume scope', () => {
  const driftOnly = {
    ...defaultRuleForm(),
    name: 'drifts',
    include_project_total: false,
    include_event_types: false,
    include_events: false,
    include_metrics: false,
    include_schema_drifts: true,
  }

  it('hides the direction, the count thresholds and the confirmation switch, and still submits', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit, initial: driftOnly })

    expect(screen.queryByRole('checkbox', { name: 'Spikes (up)' })).toBeNull()
    expect(screen.queryByLabelText('Alert when the change is at least')).toBeNull()
    expect(screen.queryByRole('checkbox', { name: 'Confirm noisy hourly counts' })).toBeNull()
    expect(screen.getByText(/alert whenever they\s+are found/)).toBeInTheDocument()
    expect(screen.getByLabelText(/re-alert the same scope for/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ include_schema_drifts: true }))
  })

  it('brings them back once a volume scope is ticked', () => {
    renderDialog({ onSubmit: vi.fn(), initial: driftOnly })
    fireEvent.click(screen.getByLabelText('Events'))
    expect(screen.getByRole('checkbox', { name: 'Spikes (up)' })).toBeInTheDocument()
    expect(screen.getByLabelText('Alert when the change is at least')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Confirm noisy hourly counts' })).toBeInTheDocument()
  })
})

describe('RuleEditorDialog — Lifecycle toggle (#258)', () => {
  it('offers the toggle with its hint, off by default, and submits it', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    const toggle = screen.getByLabelText('Lifecycle')
    expect(toggle).not.toBeChecked()
    expect(toggle.closest('label')).toHaveAttribute('title', expect.stringMatching(/sunset date/))
    fireEvent.click(toggle)
    expect(toggle).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ include_lifecycle: true }))
  })
})

describe('RuleEditorDialog — notify owners (F07, #260)', () => {
  it('offers the toggle off by default, explains it, and submits it', () => {
    const onSubmit = vi.fn()
    renderDialog({ onSubmit })

    const toggle = screen.getByRole('checkbox', {
      name: 'Email the owners of affected events and metrics',
    })
    expect(toggle).not.toBeChecked()
    expect(toggle).toHaveAccessibleDescription(/one email per delivery/)
    fireEvent.click(toggle)
    expect(toggle).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ notify_owners: true }))
  })
})
