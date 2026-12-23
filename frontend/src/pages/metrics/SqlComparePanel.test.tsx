import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SqlComparePanel } from './SqlComparePanel'

/**
 * The bucket column follows the app's zone policy (lib/datetime.ts,
 * components/ui/chart-format.ts): a sub-day bucket is an instant shown in the
 * viewer's zone, which the header names; a day or week bucket is a UTC
 * calendar day, labelled UTC. It used to print every bucket in UTC with no
 * zone, hours off the local time the rest of the app shows for it.
 */
describe('SqlComparePanel bucket times', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  const side = (bucket: string, value: number) => ({ points: [{ bucket, value }], error: null })

  function bucketCells() {
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    const header = within(rows[0]!).getAllByRole('columnheader')[0]!.textContent
    const cell = within(rows[1]!).getAllByRole('cell')[0]!.textContent
    return { header, cell }
  }

  it('shows an hourly bucket in local time and names the zone', () => {
    vi.stubEnv('TZ', 'Europe/Moscow')
    render(
      <SqlComparePanel
        saved={side('2026-12-09T07:00:00Z', 1)}
        draft={side('2026-12-09T07:00:00Z', 2)}
        unit=""
        interval="1h"
      />,
    )
    const { header, cell } = bucketCells()
    expect(header).toBe('Bucket (UTC+3)')
    expect(cell).toMatch(/Dec 9.*10:00/)
  })

  it('labels a daily bucket as the UTC day it is', () => {
    vi.stubEnv('TZ', 'America/Anchorage')
    render(
      <SqlComparePanel
        saved={side('2026-12-09T00:00:00Z', 1)}
        draft={side('2026-12-09T00:00:00Z', 2)}
        unit=""
        interval="1d"
      />,
    )
    const { header, cell } = bucketCells()
    expect(header).toBe('Bucket (UTC)')
    expect(cell).toBe('Dec 9, 2026')
  })
})

describe('SqlComparePanel percentages', () => {
  it("prints them in the app's locale, whatever the browser's is", () => {
    // `Intl.NumberFormat(undefined)` is the browser's own locale: German here.
    const NumberFormat = Intl.NumberFormat
    vi.stubGlobal('Intl', {
      ...Intl,
      DateTimeFormat: Intl.DateTimeFormat,
      NumberFormat: function (locale?: string, options?: Intl.NumberFormatOptions) {
        return new NumberFormat(locale ?? 'de-DE', options)
      },
    })
    const toLocaleString = Number.prototype.toLocaleString
    vi.spyOn(Number.prototype, 'toLocaleString').mockImplementation(function (this: number, locale, options) {
      return toLocaleString.call(this, locale ?? 'de-DE', options)
    })
    try {
      const at = (value: number) => ({ points: [{ bucket: '2026-12-09T00:00:00Z', value }], error: null })
      render(<SqlComparePanel saved={at(1000)} draft={at(1123)} unit="" interval="1d" />)
      expect(within(screen.getByRole('table')).getByText('+12.3%')).toBeInTheDocument()
    } finally {
      vi.unstubAllGlobals()
      vi.restoreAllMocks()
    }
  })
})
