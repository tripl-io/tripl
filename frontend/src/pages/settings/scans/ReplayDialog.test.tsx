import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import type { IntervalCode, ScanConfig } from '@/types'

import { CLOCK_SKEW_MARGIN_MS, ReplayDialog } from './ReplayDialog'

vi.mock('@/api/scans', () => ({
  scansApi: { replayMetrics: vi.fn(async () => ({})) },
}))

/** A Saturday afternoon, mid-bucket on every interval the backend supports. */
const NOW = new Date('2026-09-12T14:37:00Z')

/** The 15m boundary the two clock-skew cases below sit either side of. */
const QUARTER_BOUNDARY = Date.UTC(2026, 8, 12, 14, 30)

function renderDialog(interval: IntervalCode | null, days?: number) {
  const scanConfig = { id: 'scan-1', interval } as unknown as ScanConfig
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ReplayDialog slug="demo" scanConfig={scanConfig} open onOpenChange={() => {}} days={days} />
    </QueryClientProvider>,
  )
  return client
}

/**
 * The instant a date-time picker holds (its `YYYY-MM-DDTHH:mm` wire value). The
 * component formats in local time and `new Date('YYYY-MM-DDTHH:mm')` parses in
 * local time, so this round trip is exact and the assertions below hold in any
 * timezone the suite runs in.
 */
function instantOf(label: string): number {
  const value = screen.getByLabelText(label).dataset.value ?? ''
  expect(value).not.toBe('')
  return new Date(value).getTime()
}

describe('ReplayDialog — the seeded period must be one the backend accepts', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(NOW)
  })
  afterEach(() => vi.useRealTimers())

  // The defect: the period was seeded to the current LOCAL hour regardless of the
  // scan's interval, which reaches into the interval still filling on every
  // config coarser than an hour. Replay refuses that period — it holds no
  // complete bucket — so opening this dialog on a daily or weekly scan and
  // pressing Replay produced a job that could only fail.
  it.each([
    ['1d' as const, Date.UTC(2026, 8, 12), 24 * 60 * 60 * 1000],
    // 1w bins from Monday, like every warehouse adapter: the Monday before this
    // Saturday, not the Saturday itself.
    ['1w' as const, Date.UTC(2026, 8, 7), 7 * 24 * 60 * 60 * 1000],
    ['6h' as const, Date.UTC(2026, 8, 12, 12), 24 * 60 * 60 * 1000],
    ['1h' as const, Date.UTC(2026, 8, 12, 14), 24 * 60 * 60 * 1000],
    ['15m' as const, Date.UTC(2026, 8, 12, 14, 30), 24 * 60 * 60 * 1000],
  ])('ends on the last complete %s bucket', (interval, expectedTo, expectedSpan) => {
    renderDialog(interval)

    expect(instantOf('To')).toBe(expectedTo)
    expect(instantOf('To') - instantOf('From')).toBe(expectedSpan)
    // Never inside the interval that is still filling.
    expect(instantOf('To')).toBeLessThanOrEqual(NOW.getTime())
  })

  // The residual: the seed floors on the BROWSER's clock, while the backend
  // compares against `floor_to_bucket(SERVER now, interval)` with a strict `>`
  // and no tolerance. A browser running fast crosses a boundary before the
  // server does, and the dialog's own untouched default was then refused with a
  // 400. The seed waits out `CLOCK_SKEW_MARGIN_MS` of the bucket instead, which
  // costs the newest bucket only inside that margin.
  it('does not claim a bucket boundary this clock only just crossed', () => {
    // Halfway into the margin: a server clock trailing by less than the margin
    // may not have reached 14:30 yet, so the seed stays a bucket behind.
    vi.setSystemTime(new Date(QUARTER_BOUNDARY + CLOCK_SKEW_MARGIN_MS / 2))
    renderDialog('15m')

    expect(instantOf('To')).toBe(Date.UTC(2026, 8, 12, 14, 15))
    expect(instantOf('To') - instantOf('From')).toBe(24 * 60 * 60 * 1000)
  })

  it('claims the newest bucket as soon as the margin has passed', () => {
    // Just past the margin: the newest complete bucket is given up only while
    // the boundary is fresh, not for the rest of the bucket. (`shouldAdvanceTime`
    // lets the clock run during the render, so the slack is deliberate.)
    vi.setSystemTime(new Date(QUARTER_BOUNDARY + CLOCK_SKEW_MARGIN_MS + 10_000))
    renderDialog('15m')

    expect(instantOf('To')).toBe(QUARTER_BOUNDARY)
  })

  it('falls back to the hourly grid when the scan has no interval yet', () => {
    // A catalog-only scan cannot replay at all, but the dialog still mounts with
    // the danger zone, and a null interval must not index an empty grid.
    renderDialog(null)

    expect(instantOf('To')).toBe(Date.UTC(2026, 8, 12, 14))
  })

  it('seeds the last 30 days when the backfill offer opens it', () => {
    renderDialog('1h', 30)

    expect(instantOf('To')).toBe(Date.UTC(2026, 8, 12, 14))
    expect(instantOf('To') - instantOf('From')).toBe(30 * 24 * 60 * 60 * 1000)
  })
})

describe('ReplayDialog errors', () => {
  it('are shown in the dialog only, not again as a toast', async () => {
    const client = renderDialog('1h', 30)
    fireEvent.click(screen.getByRole('button', { name: 'Replay period' }))
    await waitFor(() => expect(client.getMutationCache().getAll()).toHaveLength(1))
    expect(client.getMutationCache().getAll()[0]?.options.meta).toEqual(SILENT_ERROR_META)
  })
})
