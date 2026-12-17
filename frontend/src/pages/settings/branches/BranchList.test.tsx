import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { PlanBranchSummary } from '@/types'
import { BranchList } from './BranchList'

function makeBranch(overrides: Partial<PlanBranchSummary>): PlanBranchSummary {
  return {
    id: 'main-1',
    project_id: 'p-1',
    name: 'main',
    kind: 'main',
    status: 'merged',
    description: '',
    base_revision_id: null,
    created_by: null,
    merged_at: null,
    merged_by: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

const MAIN = makeBranch({})
const FEATURE = makeBranch({
  id: 'feat-1',
  name: 'feature/checkout-funnel',
  kind: 'working',
  status: 'draft',
})

function renderList(
  selectedId: string | null,
  activeBranchId: string | null,
  waitingIds?: ReadonlySet<string>,
) {
  render(
    <BranchList
      items={[MAIN, FEATURE]}
      selectedId={selectedId}
      activeBranchId={activeBranchId}
      countsByBranch={new Map()}
      usersById={new Map()}
      onSelect={vi.fn()}
      waitingIds={waitingIds}
    />,
  )
  return {
    mainRow: screen.getByRole('button', { name: /^main/ }),
    featureRow: screen.getByRole('button', { name: /feature\/checkout-funnel/ }),
  }
}

describe('BranchList current-branch badge', () => {
  it('marks the switcher’s branch "Current", whichever row is open', () => {
    // Main is what the app shows; the feature branch is the row open on the right.
    const { mainRow, featureRow } = renderList('feat-1', null)

    expect(featureRow).toHaveAttribute('aria-current', 'true')
    const badge = within(mainRow).getByText('Current')
    expect(badge).toHaveAttribute('title', expect.stringMatching(/branch picker in the sidebar/))
    expect(within(featureRow).queryByText('Current')).toBeNull()
    expect(screen.queryByText(/You.re here/)).toBeNull()
  })

  it('moves to the feature branch once the switcher is on it', () => {
    const { mainRow, featureRow } = renderList('main-1', 'feat-1')

    expect(within(featureRow).getByText('Current')).toBeInTheDocument()
    expect(within(mainRow).queryByText('Current')).toBeNull()
  })
})

describe('BranchList "Waiting on you" filter', () => {
  it('has no such option while nothing waits on the reader', () => {
    renderList(null, null, new Set())
    expect(screen.queryByText(/Waiting on you/)).toBeNull()
  })

  it('counts the open branches waiting and filters the list to them', () => {
    renderList(null, null, new Set(['feat-1']))
    const option = screen.getByText('Waiting on you 1')
    fireEvent.click(option)
    expect(screen.getByRole('button', { name: /feature\/checkout-funnel/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^main/ })).toBeNull()
  })

  it('ignores ids of branches that are not open here', () => {
    renderList(null, null, new Set(['somewhere-else']))
    expect(screen.queryByText(/Waiting on you/)).toBeNull()
  })
})

describe('BranchList order', () => {
  it('lists main first even when the API returns it after the drafts', () => {
    render(
      <BranchList
        items={[FEATURE, MAIN]}
        selectedId={null}
        activeBranchId={null}
        countsByBranch={new Map()}
        usersById={new Map()}
        onSelect={vi.fn()}
      />,
    )
    const rows = screen.getAllByRole('button').filter(b => /main|feature\//.test(b.textContent ?? ''))
    expect(rows[0]).toHaveTextContent(/^main/)
  })
})
