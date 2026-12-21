import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { projectsApi } from '@/api/projects'
import { reconciliationApi } from '@/api/reconciliation'
import type { DeadEventsResponse } from '@/api/reconciliation'
import { DEAD_EVENT_DAYS } from '@/lib/coverage'
import type { Project, ProjectSummary } from '@/types'
import CoveragePage from './CoveragePage'

// Mirrors prod acme-ios: 2,413 non-archived events, 1,844 implemented and 568
// awaiting review — so the bar's arithmetic remainder (569) and the review tile
// (568) are deliberately one apart.
function summary(overrides: Partial<ProjectSummary> = {}): ProjectSummary {
  return {
    event_type_count: 12,
    event_count: 2413,
    active_event_count: 2413,
    implemented_event_count: 1844,
    review_pending_event_count: 568,
    archived_event_count: 0,
    variable_count: 0,
    scan_count: 3,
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

function project(overrides: Partial<ProjectSummary> = {}): Project {
  return {
    id: 'p1',
    name: 'Acme iOS',
    slug: 'acme-ios',
    description: '',
    app_version_keep_releases: 5,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    summary: summary(overrides),
  }
}

const dead: DeadEventsResponse = {
  days: 30,
  total: 93,
  items: [
    {
      event_id: 'd1',
      name: 'legacy_banner_shown',
      event_type_id: 'et-1',
      event_type_name: 'notification',
      last_seen_at: '2026-05-10T00:00:00Z',
      created_at: '2026-01-01T00:00:00Z',
    },
  ],
}

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/p/acme-ios/coverage']}>
        <Routes>
          <Route path="/p/:slug/coverage" element={<CoveragePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('CoveragePage', () => {
  // The gap panel counts implemented/live events with a creation grace period,
  // NOT the 2,413 "active events" tile 90px above it. Calling both populations
  // "active events" made the page contradict the Events page's Silent filter.
  it('names the gap panel population instead of calling it "active events"', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    expect(
      await screen.findByText('93 implemented events with no data in the last 30 days'),
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/active events with no data in the last 30 days/),
    ).not.toBeInTheDocument()

    // …and names the population in an info tip, in the user's terms rather
    // than as a cross-page footnote.
    expect(
      screen.getByRole('button', {
        name: 'About missing events',
      }),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Silent > 30d/)).not.toBeInTheDocument()
  })

  // "which ones, and who owns them?" had no answer on the page.
  it('links the not-implemented remainder to the filtered Events list and breaks it down', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    const link = await screen.findByRole('link', { name: '569 not implemented' })
    expect(link).toHaveAttribute(
      'href',
      '/p/acme-ios/events?status=draft&status=in_review&status=ready_for_dev&status=deprecated',
    )
    expect(
      // The one left over is named as a group: "1 draft, ready for dev or
      // deprecated" read as one event holding three statuses.
      screen.getByText(
        'Not implemented: 568 in review, 1 in another status (draft, ready for dev or deprecated).',
      ),
    ).toBeInTheDocument()
  })

  // The clarifier was a `title` on a wrapper beside an aria-hidden icon: out of
  // reach of a keyboard or a touch screen.
  it('explains plan coverage in a tip a keyboard can reach', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    const tip = await screen.findByRole('button', { name: 'About plan coverage' })
    expect(tip.closest('dl')).toHaveTextContent('Plan coverage')
  })

  // The Overview's Plan coverage tile links here: the same figure in the same
  // colour on both, not amber there and alarm red here.
  it('colours a low plan coverage as a warning, as the Overview does, and the review queue neutral', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(
      project({
        event_count: 1000,
        active_event_count: 1000,
        implemented_event_count: 588,
        review_pending_event_count: 6,
      }),
    )
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    expect(await screen.findByText('58.8%')).toHaveAttribute('data-tone', 'warning')
    const review = screen.getByText('In review').closest('dl') as HTMLElement
    expect(within(review).getByText('6')).not.toHaveAttribute('data-tone')
  })

  // The bar's remainder (active − implemented) includes draft/ready-for-dev
  // events, so it is not the "in review" count and must not read as it.
  it('labels the coverage bar remainder "not implemented", distinct from the review tile', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    expect(await screen.findByText('569')).toBeInTheDocument()
    expect(screen.getByText('not implemented')).toBeInTheDocument()
    expect(screen.queryByText('pending')).not.toBeInTheDocument()

    // The 568 tile is explicitly about the review queue, not the remainder.
    expect(screen.getByText('568')).toBeInTheDocument()
    expect(screen.getByText('In review')).toBeInTheDocument()
  })

  // The header "Reconciliation" link hands off to Reconciliation's Dead
  // events panel. While the two pages held their own windows (30 here, 14
  // there) the destination answered a different question than the count that
  // sent the user there — a shorter window is a WEAKER silence test, so
  // Reconciliation listed MORE events. Both now read
  // DEAD_EVENT_DAYS; ReconciliationPage.test.tsx pins the other half.
  it('queries dead events over the shared DEAD_EVENT_DAYS window', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    const deadEvents = vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    await screen.findByText(/implemented events with no data/)
    expect(deadEvents).toHaveBeenCalledWith('acme-ios', DEAD_EVENT_DAYS)
  })

  it('keeps the no-gaps message scoped to implemented events', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue({
      days: 30,
      total: 0,
      items: [],
    })

    renderPage()

    // Same wording as Reconciliation's Missing events empty state.
    expect(
      await screen.findByText('No missing events in the last 30 days'),
    ).toBeInTheDocument()
    expect(screen.getByText(/Every implemented event has recent data/)).toBeInTheDocument()
  })

  // 322 of 323 is a partial plan. The headline already said "99.7%", but the
  // bar's aria-label rounded it to "100% of active events are implemented".
  it('never announces a partial plan as 100% implemented', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(
      project({ event_count: 323, active_event_count: 323, implemented_event_count: 322 }),
    )
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    const bar = await screen.findByRole('img', { name: /of active events are implemented/ })
    expect(bar).toHaveAccessibleName(
      '99.7% of active events are implemented; 1 are not implemented yet.',
    )
    expect(bar.getAttribute('aria-label')).not.toMatch(/^100%/)
  })

  // Reconciliation's dead-event rows link to the event's monitoring page and
  // render names through <EventName>; the same list here was plain text.
  it('links each gap row to the event and renders it like Reconciliation', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue({
      days: 30,
      total: 2,
      items: [
        ...dead.items,
        {
          event_id: 'z1',
          name: '0:forecast_for_4:0',
          event_type_id: '',
          event_type_name: '',
          last_seen_at: null,
          created_at: '2026-01-01T00:00:00Z',
        },
      ],
    })

    renderPage()

    const link = await screen.findByRole('link', { name: 'legacy_banner_shown' })
    expect(link).toHaveAttribute('href', '/p/acme-ios/monitoring/event/d1')
    // 0-encoded empty segments render as placeholders, not a bare "0".
    expect(screen.getByText('forecast_for_4')).toBeInTheDocument()
    expect(screen.getAllByTitle('empty segment')).toHaveLength(2)
  })

  it('shows the event type chip only on rows that differ from the common type', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    const row = (id: string, type: string) => ({
      event_id: id,
      name: `gap_${id}`,
      event_type_id: type,
      event_type_name: type,
      last_seen_at: '2026-05-10T00:00:00Z',
      created_at: '2026-01-01T00:00:00Z',
    })
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue({
      days: 30,
      total: 3,
      items: [row('a', 'Old'), row('b', 'Old'), row('c', 'Pageview')],
    })

    renderPage()

    await screen.findByText('gap_a')
    expect(screen.getByText('Pageview')).toBeInTheDocument()
    expect(screen.queryByText('Old')).not.toBeInTheDocument()
  })

  it('hides the dead Archived tile at zero and shows it when there are archived events', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)
    const { unmount } = renderPage()
    await screen.findByText('In review')
    expect(screen.queryByText('Archived')).not.toBeInTheDocument()
    unmount()

    vi.spyOn(projectsApi, 'get').mockResolvedValue(project({ archived_event_count: 4 }))
    renderPage()
    expect(await screen.findByText('Archived')).toBeInTheDocument()
  })

  it('leaves template placeholders out of the gap list and its count', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue({
      days: 30,
      total: 2,
      items: [
        ...dead.items,
        { ...dead.items[0]!, event_id: 'p1', name: '${action}' },
      ],
    })

    renderPage()

    expect(await screen.findByText(/1 implemented event with no data/)).toBeInTheDocument()
    expect(screen.queryByText('${action}')).not.toBeInTheDocument()
    expect(screen.getByText(/1 event with placeholder names hidden/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'see Reconciliation' })).toHaveAttribute(
      'href',
      '/p/acme-ios/reconciliation',
    )
  })

  it('does not claim all events have data when the only missing one is hidden', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue({
      days: 30,
      total: 1,
      items: [{ ...dead.items[0]!, name: '${action}' }],
    })

    renderPage()

    expect(await screen.findByText(/1 event with placeholder names hidden/)).toBeInTheDocument()
    expect(screen.queryByText('Every implemented event has recent data.')).not.toBeInTheDocument()
  })

  it('says nothing about hidden events when none are hidden', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue(dead)

    renderPage()

    await screen.findByText('legacy_banner_shown')
    expect(screen.queryByText(/placeholder names/)).not.toBeInTheDocument()
  })

  it('pages the gap list with Show more and names the type only when rows differ', async () => {
    vi.spyOn(projectsApi, 'get').mockResolvedValue(project())
    const items = Array.from({ length: 60 }, (_, i) => ({
      ...dead.items[0]!,
      event_id: `g${i}`,
      name: `old_event_${i}`,
    }))
    vi.spyOn(reconciliationApi, 'deadEvents').mockResolvedValue({ days: 30, total: 60, items })

    renderPage()

    expect(await screen.findByText('Showing 50 of 60')).toBeInTheDocument()
    // Every row is a "notification": the chip would repeat 50 times.
    expect(screen.queryByText('notification')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(await screen.findByText('old_event_59')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument()
  })
})
