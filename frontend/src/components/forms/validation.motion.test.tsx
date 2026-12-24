import { afterEach, describe, expect, it, vi } from 'vitest'
import { scrollBehavior } from '@/components/ui/scroll-behavior'

describe('scrollBehavior', () => {
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    [true, 'auto'],
    [false, 'smooth'],
  ])('follows the reduced-motion preference (%s)', (reduced, expected) => {
    vi.stubGlobal('matchMedia', () => ({ matches: reduced }))
    expect(scrollBehavior()).toBe(expected)
  })
})
