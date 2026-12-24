import { describe, expect, it } from 'vitest'

const SOURCES = import.meta.glob<string>(['/src/**/*.{ts,tsx}', '!/src/**/*.test.{ts,tsx}'], {
  query: '?raw',
  import: 'default',
  eager: true,
})

describe('scripted scrolling', () => {
  it('never hard-codes smooth, which would ignore the reduced-motion preference', () => {
    const offenders = Object.entries(SOURCES)
      .filter(([, source]) => /behavior:\s*['"]smooth['"]/.test(source))
      .map(([path]) => path)
    expect(offenders).toEqual([])
  })
})
