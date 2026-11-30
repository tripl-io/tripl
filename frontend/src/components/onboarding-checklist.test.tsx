import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { toast } from 'sonner'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { AuthUser, ProjectLatestScanJob, ProjectSummary, Role } from '@/types'
import { AuthContext, type AuthContextValue } from './auth-context'
import { OnboardingChecklist } from './onboarding-checklist'
import { setOnboardingDismissed } from '@/lib/onboardingDismissal'
import { countRealSources } from './onboarding-utils'
import { type Persona } from '@/test/persona'
import { PersonaProject } from '@/test/PersonaProject'

vi.mock('sonner', () => ({ toast: vi.fn() }))

// The checklist is role-aware: it reads the current user's role
// via useAuth(), so tests must render it inside an AuthContext. `role: null`
// models an unauthenticated context (treated as a non-owner).
function authValue(role: Role | null): AuthContextValue {
  const user: AuthUser | null = role
    ? {
        id: 'u1',
        email: 'user@example.com',
        name: null,
        role,
        is_platform_admin: false,
        orgs: [],
        created_at: '2026-07-01T00:00:00Z',
        updated_at: '2026-07-01T00:00:00Z',
      }
    : null
  return {
    user,
    status: role ? 'authenticated' : 'anonymous',
    error: null,
    isLoggingOut: false,
    logout: async () => {},
    refresh: () => {},
  }
}

function makeSummary(overrides: Partial<ProjectSummary> = {}): ProjectSummary {
  return {
    event_type_count: 0,
    event_count: 0,
    active_event_count: 0,
    implemented_event_count: 0,
    review_pending_event_count: 0,
    archived_event_count: 0,
    variable_count: 0,
    scan_count: 0,
    alert_destination_count: 0,
    alert_rule_count: 0,
    monitoring_signal_count: 0,
    firing_monitor_count: 0,
    open_incident_count: 0,
    failing_scan_config_count: 0,
    latest_scan_job: null,
    latest_signal: null,
    ...overrides,
  }
}

// A scan job that actually ran — this is what ticks "Run a scan", not a merely
// seeded ScanConfig (scan_count alone no longer counts).
function executedJob(
  status: ProjectLatestScanJob['status'] = 'completed',
): ProjectLatestScanJob {
  return {
    id: 'job-1',
    scan_config_id: 'scan-1',
    scan_name: 'Nightly scan',
    status,
    started_at: '2026-07-01T00:00:00Z',
    completed_at: status === 'completed' ? '2026-07-01T00:05:00Z' : null,
    result_summary: null,
    error_message: null,
    created_at: '2026-07-01T00:05:00Z',
  }
}

function renderChecklist(props: {
  summary: ProjectSummary | undefined
  sourceCount?: number
  slug?: string
  projectId?: string
  isDemo?: boolean
  // Defaults to 'owner' so the pre-role-awareness cases (all four steps count)
  // read exactly as before.
  role?: Persona | null
}) {
  const persona = props.role === undefined ? 'owner' : props.role
  return render(
    <AuthContext.Provider value={authValue(persona === 'viewer' ? 'member' : persona)}>
      <PersonaProject persona={persona ?? 'member'}>
        <MemoryRouter>
          <OnboardingChecklist
            slug={props.slug ?? 'demo'}
            projectId={props.projectId}
            summary={props.summary}
            sourceCount={props.sourceCount ?? 0}
            isDemo={props.isDemo}
          />
        </MemoryRouter>
      </PersonaProject>
    </AuthContext.Provider>,
  )
}

// "Review imported events" ticks once an event has left the review queue:
// 10 active events, 4 still in review. Coverage stays low (3 of 10), so the
// established-project auto-hide never kicks in by accident.
const REVIEWED: Partial<ProjectSummary> = {
  active_event_count: 10,
  review_pending_event_count: 4,
  implemented_event_count: 3,
}

// Everything but alerting: a source, an executed scan, a reviewed event.
function nearlyDoneProps(): { summary: ProjectSummary; sourceCount: number } {
  return {
    summary: makeSummary({ ...REVIEWED, latest_scan_job: executedJob() }),
    sourceCount: 1,
  }
}

afterEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
})

describe('OnboardingChecklist collapse and recovery', () => {
  it('collapses back to the slim bar after "Show steps", with a real aria-expanded', () => {
    renderChecklist(nearlyDoneProps())

    const show = screen.getByRole('button', { name: /show steps/i })
    expect(show).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(show)

    const hide = screen.getByRole('button', { name: /hide steps/i })
    expect(hide).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('list', { name: 'Setup steps' })).toBeInTheDocument()

    fireEvent.click(hide)
    expect(screen.queryByRole('list', { name: 'Setup steps' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /show steps/i })).toBeInTheDocument()
  })

  it('offers Undo after a dismissal', () => {
    renderChecklist({ ...nearlyDoneProps(), projectId: 'project-1' })
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByText('3 of 4')).not.toBeInTheDocument()

    const options = vi.mocked(toast).mock.calls[0]?.[1] as {
      action: { label: string; onClick: () => void }
    }
    expect(options.action.label).toBe('Undo')
    act(() => options.action.onClick())
    expect(screen.getByText('3 of 4')).toBeInTheDocument()
  })

  it('comes back when something else brings it back, as the palette does', () => {
    // "Show getting started" in search writes the flag and navigates to the
    // Overview the reader may already be on: the card has to follow the write,
    // not wait for a remount.
    renderChecklist({ ...nearlyDoneProps(), projectId: 'project-1' })
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByText('3 of 4')).not.toBeInTheDocument()

    act(() => setOnboardingDismissed('demo', 'project-1', false))
    expect(screen.getByText('3 of 4')).toBeInTheDocument()
  })

  it('keys the dismissal on the project id, so a slug rename keeps it', () => {
    const { unmount } = renderChecklist({ ...nearlyDoneProps(), projectId: 'project-1' })
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(localStorage.getItem('tripl-onboarding-dismissed:project-1')).toBe('1')
    unmount()

    renderChecklist({ ...nearlyDoneProps(), slug: 'renamed', projectId: 'project-1' })
    expect(screen.queryByText('3 of 4')).not.toBeInTheDocument()
  })
})

describe('OnboardingChecklist', () => {
  it('orders the four steps along the fastest path, with tagged deep links', () => {
    renderChecklist({ summary: makeSummary() })

    expect(screen.getByText('Get started')).toBeInTheDocument()

    const expected: ReadonlyArray<[RegExp, string]> = [
      [/Connect a data source/, '/settings/data-sources?onboarding=source&step=1-of-4&project=demo'],
      [/Run a catalog \+ monitoring scan/, '/p/demo/scans?onboarding=scan&step=2-of-4'],
      [/Review imported events/, '/p/demo/events/review?onboarding=review&step=3-of-4'],
      [/Set up alerting/, '/p/demo/alerting?onboarding=alert&step=4-of-4'],
    ]
    for (const [name, href] of expected) {
      expect(screen.getByRole('link', { name })).toHaveAttribute('href', href)
    }
    const titles = within(screen.getByRole('list', { name: 'Setup steps' }))
      .getAllByRole('listitem')
      .map((item) => item.querySelector('a')?.textContent ?? '')
    expect(titles[0]).toMatch(/^1?Connect a data source/)
    expect(titles).toHaveLength(4)
    expect(titles[3]).toMatch(/Set up alerting/)
  })

  it('offers adding events by hand on the review step, for a project with no warehouse', () => {
    renderChecklist({ summary: makeSummary() })

    expect(
      screen.getByRole('link', { name: 'No warehouse yet? Add events by hand.' }),
    ).toHaveAttribute('href', '/p/demo/events?onboarding=review&step=3-of-4')
  })

  it('has no metric step: an alert rule needs no metric', () => {
    // A new rule watches the project total, event types and events, whose
    // volume the scan collects; catalog metrics are opt-in. The summary's
    // metric count used to add a "Define a key metric" step that stood between
    // an owner and the first alert.
    renderChecklist({ summary: makeSummary({ metric_count: 0 }) })

    expect(screen.queryByText('Define a key metric')).not.toBeInTheDocument()
    expect(screen.getByText('0 of 4')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Set up alerting/ })).toHaveAttribute(
      'href',
      '/p/demo/alerting?onboarding=alert&step=4-of-4',
    )
  })

  it('names the step count in plain words, not Plan → Observe → Govern', () => {
    renderChecklist({ summary: makeSummary() })

    expect(screen.getByText(/4 steps to your first monitored event/)).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/Plan → Observe → Govern/)
  })

  it('keeps upcoming steps at full opacity with their number', () => {
    renderChecklist({ summary: makeSummary() })

    const upcoming = screen.getByRole('link', { name: /Set up alerting/ })
    expect(upcoming).not.toHaveStyle({ opacity: '0.6' })
    expect(upcoming).toHaveTextContent(/^4/)
    expect(screen.getByRole('link', { name: /Connect a data source/ })).toHaveAttribute(
      'aria-current',
      'step',
    )
  })

  it('links "What is this?" under the title to the project glossary', () => {
    renderChecklist({ summary: makeSummary() })

    expect(screen.getByRole('link', { name: 'What is this?' })).toHaveAttribute(
      'href',
      '/p/demo/concepts',
    )
  })

  it('describes the scan step by what a run produces, not by a baseline', () => {
    // The step ticks on ANY executed run, including a Catalog only scan's, and
    // the manual Run now it asks for calls `run_scan`, which writes events and
    // fields but never a metric point. "Pull recent volume so tripl can learn
    // the baseline" was therefore false for the very run that completes it.
    renderChecklist({ summary: makeSummary() })

    const body = document.body.textContent ?? ''
    expect(body).not.toMatch(/learn the baseline/i)
    expect(body).not.toMatch(/Pull recent volume/i)
    expect(screen.getByText(/Imports your events and fields/)).toBeInTheDocument()
  })

  it('auto-derives the completed count from project state', () => {
    // scan (an EXECUTED job) and review (an event out of the queue) are done.
    renderChecklist({
      summary: makeSummary({ ...REVIEWED, latest_scan_job: executedJob() }),
    })

    expect(screen.getByText('2 of 4')).toBeInTheDocument()
    // Done steps are labelled, incomplete ones are not.
    expect(screen.getAllByText('Done')).toHaveLength(2)
  })

  it('does not tick the review step while every imported event is still in review', () => {
    renderChecklist({
      summary: makeSummary({
        active_event_count: 6,
        review_pending_event_count: 6,
        latest_scan_job: executedJob(),
      }),
      sourceCount: 1,
    })

    // Source and scan are done; nothing has left the review queue yet.
    expect(screen.getByText('2 of 4')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Review imported events/ })).toHaveAttribute(
      'aria-current',
      'step',
    )
  })

  it('does NOT count a seeded scan config with no executed job as a run scan', () => {
    // scan_count > 0 (a seeded ScanConfig) but no job has ever run — the scan
    // step must stay incomplete. Review is the only done step.
    renderChecklist({
      summary: makeSummary({ ...REVIEWED, scan_count: 3, latest_scan_job: null }),
    })

    expect(screen.getByText('1 of 4')).toBeInTheDocument()
  })

  it('does not count a merely-queued (pending) job as an executed scan', () => {
    renderChecklist({
      summary: makeSummary({ ...REVIEWED, scan_count: 1, latest_scan_job: executedJob('pending') }),
    })

    // Review done; the pending job doesn't tick the scan step.
    expect(screen.getByText('1 of 4')).toBeInTheDocument()
  })

  it('counts a connected data source toward completion', () => {
    renderChecklist({ summary: makeSummary(), sourceCount: 1 })

    expect(screen.getByText('1 of 4')).toBeInTheDocument()
  })

  // --- Role-awareness --------------------------------------
  // Connecting a data source is owner-only. A self-registered / invited user is
  // an editor, so for a non-owner that step must be discoverable-but-non-blocking
  // rather than a silent dead-end that keeps the checklist from ever finishing.

  it('still counts the data-source step for owners and shows no owner-only flag', () => {
    renderChecklist({ role: 'owner', summary: makeSummary(REVIEWED) })

    // review done → 1 of 4; the owner can action every step.
    expect(screen.getByText('1 of 4')).toBeInTheDocument()
    expect(screen.queryByText('Owner only')).not.toBeInTheDocument()
  })

  it('shows the owner-only data-source step but excludes it from a member’s progress', () => {
    // An owner already created a scan, so only the source step is the owner's.
    renderChecklist({ role: 'member', summary: makeSummary({ ...REVIEWED, scan_count: 1 }) })

    // review is done → 1 of 4: the source step is not one of the counted four.
    expect(screen.getByText('1 of 3')).toBeInTheDocument()
    // Still discoverable: the row is rendered, links to the (read-only) list,
    // and is flagged owner-only with an ask-an-owner hint.
    expect(screen.getByRole('link', { name: /Connect a data source/ })).toHaveAttribute(
      'href',
      '/settings/data-sources?onboarding=source&step=1-of-4&project=demo',
    )
    expect(screen.getByText('Owner only')).toBeInTheDocument()
    expect(screen.getByText(/ask an owner/i)).toBeInTheDocument()
    // "Next" skips the owner-only step and lands on the scan.
    expect(screen.getByRole('link', { name: /Run a catalog/ })).toHaveAttribute('aria-current', 'step')
  })

  // Creating a scan is for an organization owner or admin too; running one is an
  // editor's. An editor who created the project could not take the step, yet
  // it read as their "Next" until a scan existed.

  it('makes the first scan an owner’s step for an editor while the project has none', () => {
    renderChecklist({ role: 'member', summary: makeSummary(), sourceCount: 1 })

    // Source (connected) and scan are both the owner's: review and alerting are counted.
    expect(screen.getByText('0 of 2')).toBeInTheDocument()
    const scanRow = screen.getByRole('link', { name: /Run a catalog/ })
    expect(scanRow).not.toHaveAttribute('aria-current')
    expect(within(scanRow).getByText('Owner only')).toBeInTheDocument()
    expect(within(scanRow).getByText(/ask an owner to create the first scan/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Review imported events/ })).toHaveAttribute(
      'aria-current',
      'step',
    )

    // The same hand-off the Scans page offers, addressed to the owner.
    fireEvent.click(screen.getByRole('button', { name: 'Send instructions to the owner' }))
    const text = (screen.getByRole('textbox') as HTMLTextAreaElement).value
    expect(text).toContain('Could you create the first scan in tripl?')
    expect(text).toContain('/p/demo/scans')
  })

  it('offers one hand-off, to connect a source, when an editor’s project has neither', () => {
    renderChecklist({ role: 'member', summary: makeSummary(), sourceCount: 0 })

    expect(screen.getAllByText('Owner only')).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: 'Send instructions to the owner' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Send instructions to the owner' }))
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toContain(
      'Could you connect our warehouse to tripl?',
    )
  })

  it('gives the first scan back to the editor once a scan exists', () => {
    renderChecklist({ role: 'member', summary: makeSummary({ ...REVIEWED, scan_count: 1 }), sourceCount: 1 })

    expect(screen.getByText('1 of 3')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Run a catalog/ })).toHaveAttribute('aria-current', 'step')
    expect(screen.queryByText('Owner only')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send instructions to the owner' })).not.toBeInTheDocument()
  })

  it('keeps the card, with the hand-off, when an editor finished their steps before any scan', () => {
    // Events added by hand and alerting set up: both counted steps are done,
    // yet the project has no scan. The card must not hide.
    renderChecklist({
      role: 'member',
      summary: makeSummary({ ...REVIEWED, alert_destination_count: 1, alert_rule_count: 1 }),
      sourceCount: 1,
    })

    expect(screen.getByText('Get started')).toBeInTheDocument()
    expect(screen.getByText('2 of 2')).toBeInTheDocument()
    expect(screen.getByText('Owner only')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send instructions to the owner' })).toBeInTheDocument()
  })

  it('does not fold into the compact bar while the first scan waits on an owner', () => {
    renderChecklist({ role: 'member', summary: makeSummary(REVIEWED), sourceCount: 1 })

    expect(screen.queryByText(/Almost set up/)).not.toBeInTheDocument()
    expect(screen.getByText('1 of 2')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send instructions to the owner' })).toBeInTheDocument()
  })

  it('leaves the first scan to an owner as an ordinary step', () => {
    renderChecklist({ role: 'owner', summary: makeSummary(REVIEWED), sourceCount: 1 })

    expect(screen.getByText('2 of 4')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Run a catalog/ })).toHaveAttribute('aria-current', 'step')
    expect(screen.queryByText('Owner only')).not.toBeInTheDocument()
  })

  it('is not shown to a viewer of the project, who can take none of its steps', () => {
    // Scans, review and alerting are editor-gated and sources owner-only; the
    // card could never reach done for this role and just sat there.
    renderChecklist({ role: 'viewer', summary: makeSummary(REVIEWED) })

    expect(screen.queryByRole('list', { name: 'Setup steps' })).not.toBeInTheDocument()
    expect(screen.queryByText(/of \d/)).not.toBeInTheDocument()
  })

  it('treats an anonymous (no-user) context as a non-owner', () => {
    renderChecklist({ role: null, summary: makeSummary({ ...REVIEWED, scan_count: 1 }) })

    expect(screen.getByText('1 of 3')).toBeInTheDocument()
    expect(screen.getByText('Owner only')).toBeInTheDocument()
  })

  it('lets a member complete the checklist without connecting a data source', () => {
    // All four editor-actionable steps are done; no real source (an owner's job).
    // The checklist reaches done and hides instead of being stuck forever.
    const { container } = renderChecklist({
      role: 'member',
      summary: makeSummary({
        ...REVIEWED,
        scan_count: 1,
        latest_scan_job: executedJob(),
        alert_destination_count: 1,
        alert_rule_count: 1,
      }),
      sourceCount: 0,
    })

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    expect(screen.queryByText(/Almost set up/)).not.toBeInTheDocument()
    expect(container).toBeEmptyDOMElement()
  })

  it('names the real remaining step (not the owner-only source) in a member’s compact bar', () => {
    renderChecklist({
      role: 'member',
      summary: makeSummary({ ...REVIEWED, scan_count: 1, latest_scan_job: executedJob() }),
      sourceCount: 0,
    })

    // scan + review done → 2 of 3 for an editor; alerting is the one
    // remaining actionable step, and the owner-only source is never named here.
    expect(screen.getByText('2 of 3')).toBeInTheDocument()
    expect(screen.getByText(/1 step left: Set up alerting/)).toBeInTheDocument()
  })

  it('shows an already-connected source as done for a member, still out of 4', () => {
    // An owner has connected a source (sourceCount > 0): the step is genuinely
    // done. It renders as Done but stays outside the editor's 4-step tally.
    renderChecklist({
      role: 'member',
      summary: makeSummary({ ...REVIEWED, scan_count: 1 }),
      sourceCount: 1,
    })

    expect(screen.getByText('1 of 3')).toBeInTheDocument()
    expect(screen.queryByText('Owner only')).not.toBeInTheDocument()
    // Both review and the connected source render a Done badge.
    expect(screen.getAllByText('Done')).toHaveLength(2)
  })

  it('collapses to a compact bar once all but the last step are done (fix #13)', () => {
    // 3 of 4 done — everything except alerting → slim bar, not the full card.
    renderChecklist(nearlyDoneProps())

    expect(screen.getByText('3 of 4')).toBeInTheDocument()
    // The tall card header and its step rows are hidden until expanded.
    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    expect(screen.queryByText('Review imported events')).not.toBeInTheDocument()

    // Expanding reveals the full multi-row checklist.
    fireEvent.click(screen.getByRole('button', { name: /show steps/i }))
    expect(screen.getByText('Get started')).toBeInTheDocument()
    expect(screen.getByText('Set up alerting')).toBeInTheDocument()
  })

  it('can still be dismissed from the compact bar (fix #13)', () => {
    renderChecklist(nearlyDoneProps())

    expect(screen.getByText('3 of 4')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))

    expect(screen.queryByText('3 of 4')).not.toBeInTheDocument()
    expect(localStorage.getItem('tripl-onboarding-dismissed:demo')).toBe('1')
  })

  it('auto-hides once every step is complete', () => {
    const props = nearlyDoneProps()
    renderChecklist({
      ...props,
      summary: { ...props.summary, alert_destination_count: 1, alert_rule_count: 1 },
    })

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
  })

  // --- "Set up alerting" needs a ROUTE, not just a channel ---
  // A destination with no enabled rule delivers nothing: rules decide which
  // signals matter and where they go. Ticking the step on the destination alone
  // let a user stop half-way and read a complete checklist over an alerting
  // setup that could never reach anyone.

  it('does not complete "Set up alerting" on a destination with no rule', () => {
    const props = nearlyDoneProps()
    renderChecklist({
      ...props,
      summary: { ...props.summary, alert_destination_count: 1, alert_rule_count: 0 },
    })

    // Three of four: the destination exists but routes nothing, so the card
    // still points at alerting instead of vanishing at "4 of 4".
    expect(screen.getByText('3 of 4')).toBeInTheDocument()
    expect(screen.getByText(/1 step left: Set up alerting/)).toBeInTheDocument()
  })

  it('completes "Set up alerting" once a rule is bound to the destination', () => {
    const props = nearlyDoneProps()
    const { container } = renderChecklist({
      ...props,
      summary: { ...props.summary, alert_destination_count: 1, alert_rule_count: 1 },
    })

    expect(container).toBeEmptyDOMElement()
  })

  it('does not complete alerting on a rule with no destination', () => {
    // Defensive: the two counters are independent on the wire, and a rule
    // cannot route without a channel any more than the reverse.
    const props = nearlyDoneProps()
    renderChecklist({
      ...props,
      summary: { ...props.summary, alert_destination_count: 0, alert_rule_count: 1 },
    })

    expect(screen.getByText('3 of 4')).toBeInTheDocument()
  })

  it('tells the user a RULE is what routes anomalies', () => {
    renderChecklist({ summary: makeSummary(REVIEWED), sourceCount: 1 })

    // The old hint ("Add a destination so anomalies reach your team.") taught
    // the same wrong model the done-check encoded.
    expect(screen.getByText(/the rule is what routes anomalies/i)).toBeInTheDocument()
    expect(screen.queryByText(/Add a destination so anomalies reach your team/)).toBeNull()
  })

  it('auto-hides for an established project when only optional steps remain', () => {
    // acme-android-shaped: high coverage, real scans and sources, but alerting
    // was deliberately never wired up. The core loop is
    // set up, so a "3 of 4" that may never reach 4 should disappear, not become
    // permanent chrome.
    const { container } = renderChecklist({
      summary: makeSummary({
        event_type_count: 12,
        active_event_count: 724,
        implemented_event_count: 673, // ~93% coverage
        latest_scan_job: executedJob(),
        // alert_destination_count stays 0 — the skipped optional step
      }),
      sourceCount: 1,
    })

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    expect(screen.queryByText(/Almost set up/)).not.toBeInTheDocument()
    expect(container).toBeEmptyDOMElement()
  })

  it('keeps showing for a young low-coverage project even at 3 of 4', () => {
    // Same optional step outstanding, but coverage is far below the mature
    // threshold — a genuinely new project, so the guidance stays visible.
    renderChecklist({
      summary: makeSummary({
        event_type_count: 12,
        active_event_count: 724,
        implemented_event_count: 5, // ~0.7% coverage
        latest_scan_job: executedJob(),
      }),
      sourceCount: 1,
    })

    expect(screen.getByText('3 of 4')).toBeInTheDocument()
    expect(screen.getByText(/Almost set up/)).toBeInTheDocument()
  })

  it('names the single remaining step inline in the compact bar', () => {
    renderChecklist(nearlyDoneProps())

    expect(screen.getByText(/1 step left: Set up alerting/)).toBeInTheDocument()
  })

  it('renders nothing for a demo project even when a step is outstanding', () => {
    // A demo's only source is synthetic (excluded from sourceCount), so the
    // "Connect a data source" step could never complete — this otherwise yields
    // "3 of 4" and a permanent "Almost set up" bar. Demos own their onboarding
    // (DemoWelcomePanel + coach), so the checklist must render nothing.
    const { container } = renderChecklist({ ...nearlyDoneProps(), isDemo: true })

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    expect(screen.queryByText(/Almost set up/)).not.toBeInTheDocument()
    expect(screen.queryByText('Connect a data source')).not.toBeInTheDocument()
    expect(container).toBeEmptyDOMElement()
  })

  it('still shows the compact bar for a non-demo project with the same "3 of 4" state', () => {
    // Regression guard: the isDemo hide must not swallow real projects. The same
    // summary that a demo hides renders the "Almost set up" bar when not a demo.
    renderChecklist({ ...nearlyDoneProps(), isDemo: false })

    expect(screen.getByText('3 of 4')).toBeInTheDocument()
    expect(screen.getByText(/Almost set up/)).toBeInTheDocument()
  })

  it('renders nothing while the summary is still loading', () => {
    const { container } = renderChecklist({ summary: undefined })

    expect(container).toBeEmptyDOMElement()
  })

  it('is dismissible and persists the dismissal per project', () => {
    renderChecklist({ summary: makeSummary() })

    expect(screen.getByText('Get started')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    expect(localStorage.getItem('tripl-onboarding-dismissed:demo')).toBe('1')
  })

  it('stays hidden on a later visit when already dismissed', () => {
    localStorage.setItem('tripl-onboarding-dismissed:demo', '1')
    renderChecklist({ summary: makeSummary() })

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
  })

  it('keeps the dismissal across a full remount (localStorage persistence)', () => {
    // Dismiss, unmount the whole tree, then mount a fresh instance (e.g. the user
    // navigates away and back). The X must be remembered, not reset on remount.
    const first = renderChecklist({ summary: makeSummary() })
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    first.unmount()

    renderChecklist({ summary: makeSummary() })

    expect(screen.queryByText('Get started')).not.toBeInTheDocument()
    expect(localStorage.getItem('tripl-onboarding-dismissed:demo')).toBe('1')
  })
})

describe('countRealSources', () => {
  it('excludes synthetic demo sources from the real-source count', () => {
    const sources = [
      { is_synthetic: true },
      { is_synthetic: false },
      { is_synthetic: false },
    ]
    // The demo's synthetic warehouse must NOT count as connecting a real source.
    expect(countRealSources(sources)).toBe(2)
  })

  it('treats a source with no synthetic flag as real', () => {
    expect(countRealSources([{}, { is_synthetic: false }])).toBe(2)
  })

  it('returns zero for a demo whose only source is synthetic', () => {
    expect(countRealSources([{ is_synthetic: true }])).toBe(0)
  })

  it('never counts the demo warehouse as real, even without the flag', () => {
    // The flag is the server's word; the type is the guard if a new demo type
    // ever arrives without it.
    expect(countRealSources([{ db_type: 'demo' }, { db_type: 'synthetic' }])).toBe(0)
    expect(countRealSources([{ db_type: 'demo', is_synthetic: true }, { db_type: 'postgres' }])).toBe(1)
  })
})
