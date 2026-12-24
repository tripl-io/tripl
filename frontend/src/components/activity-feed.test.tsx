import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { ActivityItem } from '@/types'
import { ActivityFeed, type ActivityFeedVariant } from './activity-feed'

function item(overrides: Partial<ActivityItem>): ActivityItem {
  return {
    id: 'event:e1',
    project_id: 'project-1',
    project_slug: 'demo',
    project_name: 'Demo',
    type: 'event',
    action: 'implemented',
    subject: 'Signup',
    next_step: null,
    severity: 'low',
    title: 'Event implemented: Signup',
    detail: 'Signup',
    occurred_at: '2026-06-25T10:00:00Z',
    target_path: '/p/demo/events/e1',
    ...overrides,
  }
}

function renderFeed(items: ActivityItem[], variant: ActivityFeedVariant) {
  return render(
    <MemoryRouter>
      <ActivityFeed items={items} variant={variant} />
    </MemoryRouter>,
  )
}

const VARIANTS: ActivityFeedVariant[] = ['rail', 'panel']

// The Overview's "Recent activity" card and the activity rail render these same
// rows. While the card kept its own copy, each fix landed in one place only.
describe.each(VARIANTS)('ActivityFeed (%s)', (variant) => {
  it('names a scan-generated event by its values, not its key=value signature', () => {
    renderFeed(
      [item({
          action: 'added',
          subject: 'event_name=Home Screen View | screen_name=Home',
          title: 'Event created: event_name=Home Screen View | screen_name=Home',
        })],
      variant,
    )

    expect(screen.getByText('Event created: Home Screen View · Home')).toBeInTheDocument()
    expect(screen.queryByText(/event_name=/)).not.toBeInTheDocument()
  })

  it("shows a failed scan's error in words, never the raw exception", () => {
    renderFeed(
      [
        item({
          id: 'scan:j1',
          type: 'scan',
          action: 'failed',
          subject: 'Nightly metrics',
          next_step: 'Fix scan',
          severity: 'high',
          title: 'Scan failed: Nightly metrics',
          detail:
            "HTTPSConnectionPool(host='clickhouse.internal', port=8443): Read timed out. (read timeout=30)",
          target_path: null,
        }),
      ],
      variant,
    )

    expect(
      screen.getByText('Scan failed: the data source did not respond in time.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/clickhouse\.internal/)).not.toBeInTheDocument()
  })

  it('opens a row at the target_path the server sent', () => {
    renderFeed(
      [
        item({
          id: 'alert-delivery:dlv-1',
          type: 'alert',
          action: 'sent',
          subject: 'Volume spike',
          severity: 'medium',
          title: 'Alert sent: Volume spike',
          detail: 'Slack · #alerts',
          target_path: '/p/demo/alerting/dlv-1',
        }),
      ],
      variant,
    )

    expect(screen.getByRole('link', { name: /Alert sent: Volume spike/ })).toHaveAttribute(
      'href',
      '/p/demo/alerting/dlv-1',
    )
  })

  it("collapses a scan's burst into one row that expands", () => {
    const burst = ['Signup', 'Login', 'Logout'].map((name, index) =>
      item({ id: `event:${name}`, subject: name, title: `Event implemented: ${name}`, detail: name, occurred_at: `2026-06-25T10:00:0${index}Z` }),
    )
    renderFeed(burst, variant)

    const summary = screen.getByRole('button', { name: /3 events implemented/ })
    expect(summary).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('link', { name: /Event implemented: Signup/ })).not.toBeInTheDocument()

    fireEvent.click(summary)
    expect(screen.getByRole('link', { name: /Event implemented: Signup/ })).toBeInTheDocument()
  })
})

describe.each(VARIANTS)('ActivityFeed open groups (%s)', (variant) => {
  const run = (index: number) =>
    item({
      id: `scan-job:${index}`,
      type: 'scan',
      action: 'completed',
      subject: 'Nightly',
      title: 'Scan completed: Nightly',
      occurred_at: `2026-06-25T10:00:0${index}Z`,
    })

  it.each([
    ['a new run arrives', [3, 2, 1, 0], /4 runs completed/],
    ['a new run pushes the oldest off a capped feed', [3, 2, 1], /3 runs completed/],
  ])('stays open when %s', (_when, next, summary) => {
    const feed = (indexes: number[]) => (
      <MemoryRouter>
        <ActivityFeed items={indexes.map(run)} variant={variant} />
      </MemoryRouter>
    )
    const view = render(feed([2, 1, 0]))
    fireEvent.click(screen.getByRole('button', { name: /3 runs completed/ }))

    view.rerender(feed(next))

    expect(screen.getByRole('button', { name: summary })).toHaveAttribute('aria-expanded', 'true')
  })
})

describe.each(VARIANTS)('ActivityFeed structured fields (%s)', (variant) => {
  it('tells event kinds apart by action, not by the title text', () => {
    // Same title stem on purpose: only the action differs.
    const { container } = renderFeed(
      [
        item({ id: 'event:a', action: 'archived', subject: 'A', title: 'x' }),
        item({ id: 'event:b', action: 'needs_review', subject: 'B', title: 'x', next_step: 'Review' }),
        item({ id: 'event:c', action: 'implemented', subject: 'C', title: 'x' }),
      ],
      variant,
    )
    const icons = Array.from(container.querySelectorAll('svg')).map((svg) => svg.getAttribute('class'))
    expect(new Set(icons).size).toBe(3)
  })

  it('words a burst from the action, with the plural verb', () => {
    const burst = ['A', 'B', 'C', 'D', 'E', 'F'].map((name, index) =>
      item({
        id: `event:${name}`,
        action: 'needs_review',
        subject: name,
        next_step: 'Review',
        title: `Event needs review: ${name}`,
        occurred_at: `2026-06-25T10:00:0${index}Z`,
      }),
    )
    renderFeed(burst, variant)

    expect(screen.getByRole('button', { name: /6 events need review/ })).toBeInTheDocument()
    expect(screen.getByText('A, B, C +3 more')).toBeInTheDocument()
  })

  it('names three runs of one scan "runs completed"', () => {
    const runs = [0, 1, 2].map((index) =>
      item({
        id: `scan-job:${index}`,
        type: 'scan',
        action: 'completed',
        subject: 'Nightly',
        title: 'Scan completed: Nightly',
        occurred_at: `2026-06-25T10:00:0${index}Z`,
      }),
    )
    renderFeed(runs, variant)
    expect(screen.getByRole('button', { name: /3 runs completed/ })).toBeInTheDocument()
  })

  it('shows the next step inside the row link, not as a second link', () => {
    renderFeed(
      [
        item({
          id: 'scan-job:j1',
          type: 'scan',
          action: 'failed',
          subject: 'Nightly',
          next_step: 'Fix scan',
          severity: 'high',
          title: 'Scan failed: Nightly',
          target_path: '/p/demo/scans/cfg-1',
        }),
      ],
      variant,
    )

    const link = screen.getByRole('link', { name: /Scan failed: Nightly/ })
    expect(link).toHaveAttribute('href', '/p/demo/scans/cfg-1')
    expect(link).toHaveTextContent('Fix scan →')
    expect(screen.getAllByRole('link')).toHaveLength(1)
  })

  it('shows no next step when nobody owes one', () => {
    renderFeed([item({})], variant)
    expect(screen.queryByText(/→/)).not.toBeInTheDocument()
  })
})

describe('ActivityFeed panel rows', () => {
  it('keeps the full title on hover where the row cuts it to one line', () => {
    renderFeed(
      [
        item({
          title: 'Scan failed: Nightly metrics',
          type: 'scan',
          action: 'failed',
          subject: 'Nightly metrics',
          target_path: null,
        }),
      ],
      'panel',
    )

    expect(screen.getByText('Scan failed: Nightly metrics')).toHaveAttribute(
      'title',
      'Scan failed: Nightly metrics',
    )
  })
})
