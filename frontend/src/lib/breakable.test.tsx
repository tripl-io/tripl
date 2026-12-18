import { render } from '@testing-library/react'
import { expect, it } from 'vitest'
import { breakable } from './breakable'

it('keeps the text whole and offers a break after each separator', () => {
  const { container } = render(<span>{breakable('spot:confirm:weather_alert')}</span>)
  expect(container.textContent).toBe('spot:confirm:weather_alert')
  expect(container.querySelectorAll('wbr')).toHaveLength(3)
})
