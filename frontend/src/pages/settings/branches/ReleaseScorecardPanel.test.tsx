import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PlanBranchSummary, ReleaseScorecard } from '@/types'
import { ReleaseScorecardPanel } from './ReleaseScorecardPanel'

vi.mock('@/api/releases', () => ({ releasesApi: { list: vi.fn(), scorecard: vi.fn() } }))

import { releasesApi } from '@/api/releases'

const scan = {
  scan_config_id: 's1',
  scan_name: 'Main scan',
  app_version_column: 'app_version',
  platform_column: null,
  status: 'live' as const,
  matched_versions: ['6.21.0'],
  first_seen_at: null,
  live_since: null,
  latest_bucket: null,
}

function scorecard(over: Partial<ReleaseScorecard> = {}): ReleaseScorecard {
  return {
    version: '6.21.0',
    status: 'live',
    live_since: null,
    scans: [scan],
    branches: [{ id: 'b-1', name: 'feat', status: 'merged', merged_at: null, scope_known: true }],
    events: [],
    totals: {
      events: 0,
      arrived: 0,
      arrived_late: 0,
      too_early: 0,
      missing: 0,
      not_in_scan: 0,
      unknown: 0,
      breaks_contract: 0,
    },
    warnings: [],
    ...over,
  }
}

function branch(over: Partial<PlanBranchSummary> = {}): PlanBranchSummary {
  return {
    id: 'b-1',
    status: 'merged',
    target_version: '6.21.0',
    ...over,
  } as PlanBranchSummary
}

function renderPanel(b: PlanBranchSummary) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <ReleaseScorecardPanel slug="demo" branch={b} />
    </QueryClientProvider>,
  )
}

describe('ReleaseScorecardPanel', () => {
  beforeEach(() => {
    vi.mocked(releasesApi.scorecard).mockReset()
  })

  it('asks for nothing and renders nothing without a target version', () => {
    const { container } = renderPanel(branch({ target_version: null }))
    expect(container).toBeEmptyDOMElement()
    expect(releasesApi.scorecard).not.toHaveBeenCalled()
  })

  it('renders nothing for a closed branch, which the server does not score', () => {
    const { container } = renderPanel(branch({ status: 'closed' }))
    expect(container).toBeEmptyDOMElement()
    expect(releasesApi.scorecard).not.toHaveBeenCalled()
  })

  it('lists events, worst first, with a verdict chip and contract notes', async () => {
    vi.mocked(releasesApi.scorecard).mockResolvedValue(
      scorecard({
        totals: { ...scorecard().totals, events: 2, arrived: 1, missing: 1 },
        events: [
          {
            event_id: 'e1',
            branch_id: 'b-1',
            event_type_name: 'checkout',
            name: 'started',
            deleted: false,
            verdict: 'arrived',
            cells: [{ scan_config_id: 's1', verdict: 'arrived', target_count: 5 }],
            contract: [{ kind: 'schema_drift', summary: 'a field went missing' }],
          },
          {
            event_id: 'e2',
            branch_id: 'b-1',
            event_type_name: 'checkout',
            name: 'done',
            deleted: false,
            verdict: 'missing',
            cells: [{ scan_config_id: 's1', verdict: 'missing', target_count: 0 }],
            in_code: [{ path: 'src/pay.ts', line: 9, status: 'ok' }],
          },
        ],
      }),
    )
    renderPanel(branch())

    expect(await screen.findByText('2 events: 1 arrived, 1 missing')).toBeInTheDocument()
    const rows = screen.getAllByRole('listitem').filter((li) => li.textContent?.includes('checkout:'))
    expect(rows[0]).toHaveTextContent('checkout:done')
    expect(screen.getByText('Missing')).toBeInTheDocument()
    expect(screen.getByText('In code: src/pay.ts:9')).toBeInTheDocument()
    expect(screen.getByText(/Open finding: a field went missing/)).toBeInTheDocument()
  })

  it('says the list is unknown when no event list was saved', async () => {
    vi.mocked(releasesApi.scorecard).mockResolvedValue(
      scorecard({
        branches: [{ id: 'b-1', name: 'f', status: 'merged', merged_at: null, scope_known: false }],
      }),
    )
    renderPanel(branch())
    expect(await screen.findByText('The event list for this branch is unknown.')).toBeInTheDocument()
  })

  it('lists events only after the merge', async () => {
    vi.mocked(releasesApi.scorecard).mockResolvedValue(scorecard({ status: 'not_seen' }))
    renderPanel(branch({ status: 'draft' }))
    expect(await screen.findByText('Events are listed once this branch merges.')).toBeInTheDocument()
    expect(screen.getByText('Not seen yet')).toBeInTheDocument()
  })

  it('marks a removed event and shows no verdict chips for it', async () => {
    vi.mocked(releasesApi.scorecard).mockResolvedValue(
      scorecard({
        totals: { ...scorecard().totals, events: 1, unknown: 1 },
        events: [
          {
            event_id: 'e3',
            branch_id: 'b-1',
            event_type_name: null,
            name: 'gone',
            deleted: true,
            verdict: 'unknown',
            cells: [],
          },
        ],
      }),
    )
    renderPanel(branch())
    expect(await screen.findByText('removed from the plan since merge')).toBeInTheDocument()
  })
})
