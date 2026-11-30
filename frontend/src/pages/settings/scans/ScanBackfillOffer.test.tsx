import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ScanConfig, ScanJob } from '@/types'

import { firstReadForBackfill, JOBS_PAGE_SIZE } from './scanBackfill'
import { ScanBackfillOffer } from './ScanBackfillOffer'

const scan = {
  id: 'scan-1',
  name: 'Web events',
  time_column: 'event_time',
  interval: '1h',
} as unknown as ScanConfig

function job(status: ScanJob['status'], summary: Record<string, unknown> | null = {}): ScanJob {
  return { id: `job-${Math.random()}`, status, result_summary: summary } as unknown as ScanJob
}

afterEach(() => {
  localStorage.clear()
})

describe('firstReadForBackfill', () => {
  it('offers after the first completed read', () => {
    const first = job('completed', { query_rows_scanned: 1200 })
    expect(firstReadForBackfill(scan, [first])).toBe(first)
  })

  it('quotes the oldest completed read (jobs come newest first)', () => {
    const oldest = job('completed', { query_rows_scanned: 10 })
    expect(firstReadForBackfill(scan, [job('completed'), job('failed'), oldest])).toBe(oldest)
  })

  it.each([
    ['no completed read yet', [job('failed')]],
    ['a run still going', [job('running'), job('completed')]],
    ['a replay already ran', [job('completed', { replay_chunks_total: 30 }), job('completed')]],
  ])('does not offer with %s', (_label, jobs) => {
    expect(firstReadForBackfill(scan, jobs)).toBeNull()
  })

  it('does not offer for an established scan whose history fills the jobs page', () => {
    const page = Array.from({ length: JOBS_PAGE_SIZE }, () => job('completed'))
    expect(firstReadForBackfill(scan, page)).toBeNull()
  })

  it.each(['1d', '1w'])('does not offer when the first read of a %s scan already reached 30 days', interval => {
    expect(firstReadForBackfill({ ...scan, interval } as unknown as ScanConfig, [job('completed')])).toBeNull()
  })

  it('does not offer for a scan that cannot replay', () => {
    const noInterval = { ...scan, interval: null } as unknown as ScanConfig
    expect(firstReadForBackfill(noInterval, [job('completed')])).toBeNull()
  })
})

describe('ScanBackfillOffer', () => {
  it('offers an owner the 30-day replay and says replay has no estimate', () => {
    const onReplay = vi.fn()
    render(
      <ScanBackfillOffer
        scanConfig={scan}
        jobs={[job('completed', { query_rows_scanned: 1200 })]}
        isOwner
        isDemo={false}
        onReplay={onReplay}
      />,
    )
    expect(screen.getByRole('heading', { name: 'Fill in the last 30 days?' })).toBeInTheDocument()
    expect(screen.getByText(/The first read worked and went back 30 hours/)).toBeInTheDocument()
    expect(screen.getByText(/tripl has no cost estimate for a replay/)).toHaveTextContent('1,200 rows')
    fireEvent.click(screen.getByRole('button', { name: 'Replay the last 30 days…' }))
    expect(onReplay).toHaveBeenCalledOnce()
  })

  it('gives anyone else copyable instructions for the owner instead', () => {
    render(
      <ScanBackfillOffer
        scanConfig={scan}
        jobs={[job('completed')]}
        isOwner={false}
        isDemo={false}
        onReplay={() => {}}
      />,
    )
    expect(screen.queryByRole('button', { name: /Replay the last/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Send instructions to the owner' }))
    const text = screen.getByRole('textbox', { name: 'Instructions for the owner' }) as HTMLTextAreaElement
    expect(text.value).toContain('the scan "Web events"')
    expect(text.value).toContain('Replay a period…')
    expect(text.value).toContain('rewrites its metric points')
    expect(text.value).not.toContain('deletes nothing')
    expect(screen.getByRole('button', { name: 'Copy text' })).toBeInTheDocument()
  })

  it('does not offer on a demo project, whose history is already filled in', () => {
    render(
      <ScanBackfillOffer scanConfig={scan} jobs={[job('completed')]} isOwner isDemo onReplay={() => {}} />,
    )
    expect(screen.queryByText('Fill in the last 30 days?')).not.toBeInTheDocument()
  })

  it('stays dismissed once dismissed', () => {
    const props = { scanConfig: scan, jobs: [job('completed')], isOwner: true, isDemo: false, onReplay: () => {} }
    const { unmount } = render(<ScanBackfillOffer {...props} />)
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByText('Fill in the last 30 days?')).not.toBeInTheDocument()
    unmount()
    render(<ScanBackfillOffer {...props} />)
    expect(screen.queryByText('Fill in the last 30 days?')).not.toBeInTheDocument()
  })
})
