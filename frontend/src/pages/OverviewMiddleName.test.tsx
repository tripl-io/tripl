import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { MiddleTruncatedName } from './OverviewMiddleName'

describe('MiddleTruncatedName', () => {
  it('keeps a short name whole', () => {
    render(<MiddleTruncatedName name="page_open" />)
    expect(screen.getByText('page_open')).toHaveAttribute('title', 'page_open')
  })

  it('keeps the suffix visible and the full name readable for a long one', () => {
    const name = 'page_trial_post_paywall_updates_chosen_variant_b'
    const { container } = render(<MiddleTruncatedName name={name} />)
    expect(screen.getByText(name)).toBeInTheDocument()
    expect(container.firstElementChild).toHaveAttribute('title', name)
    expect(container.textContent).toContain(name.slice(-12))
  })
})
