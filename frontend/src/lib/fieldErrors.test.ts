// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { focusField } from './fieldErrors'

afterEach(() => {
  vi.restoreAllMocks()
  document.body.replaceChildren()
})

describe('focusField', () => {
  it.each([
    { reduced: false, behavior: 'smooth' },
    { reduced: true, behavior: 'auto' },
  ])('scrolls with behavior $behavior when reduced motion is $reduced', ({ reduced, behavior }) => {
    vi.spyOn(window, 'matchMedia').mockImplementation(
      query => ({ matches: reduced && query === '(prefers-reduced-motion: reduce)' }) as MediaQueryList,
    )
    const input = document.createElement('input')
    input.id = 'name'
    const scroll = vi.fn()
    input.scrollIntoView = scroll
    document.body.appendChild(input)

    focusField('name')

    expect(scroll).toHaveBeenCalledWith({ behavior, block: 'center' })
    expect(input).toHaveFocus()
  })
})
