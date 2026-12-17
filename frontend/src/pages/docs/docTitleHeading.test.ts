import { describe, expect, it } from 'vitest'
import { withoutTitleHeading } from './docTitleHeading'

describe('withoutTitleHeading', () => {
  it('drops a first heading that repeats the title, and nothing else', () => {
    expect(withoutTitleHeading('# Checkout\n\nBody', 'checkout')).toBe('Body')
    expect(withoutTitleHeading('# Other\n\nBody', 'Checkout')).toBe('# Other\n\nBody')
    expect(withoutTitleHeading('Intro\n# Checkout\n', 'Checkout')).toBe('Intro\n# Checkout\n')
  })
})
