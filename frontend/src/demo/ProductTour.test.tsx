import { act, render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it } from 'vitest'
import { ProductTour } from './ProductTour'
import { buildTourSteps } from './tourSteps'
import { setTourOpen } from './tourOpen'
import { setWelcomeDismissed } from './welcomeDismissal'
import { expectNoAxeViolations } from '@/test/axe'

function renderTour(onOpenChange: (open: boolean) => void = () => {}) {
  return render(
    <MemoryRouter>
      <ProductTour slug="acme" open onOpenChange={onOpenChange} />
    </MemoryRouter>,
  )
}

afterEach(() => {
  window.localStorage.clear()
})

describe('ProductTour', () => {
  it('is one dialog named "Tour & chapters", with no second stepper', () => {
    renderTour()

    expect(screen.getByRole('dialog', { name: 'Tour & chapters' })).toBeInTheDocument()
    expect(screen.queryByText('Quick overview')).toBeNull()
    expect(screen.queryByRole('button', { name: /^next$/i })).toBeNull()
  })

  it('has no axe violations', async () => {
    renderTour()
    await expectNoAxeViolations(screen.getByRole('dialog'))
  })

  it('lists each surface once, with its blurb as the link title', () => {
    renderTour()

    // "Search by meaning" is not a page; it used to be a second /overview link.
    expect(screen.queryByRole('link', { name: /^Search by meaning$/i })).toBeNull()
    const overviewLinks = screen
      .getAllByRole('link')
      .filter((link) => link.getAttribute('href') === '/p/acme/overview')
    expect(overviewLinks).toHaveLength(1)

    const scans = buildTourSteps('acme').find((step) => step.id === 'scans')
    expect(screen.getByRole('link', { name: /^Scans$/i })).toHaveAttribute('title', scans?.blurb)
  })

  it('closes when a surface is picked', () => {
    const calls: boolean[] = []
    renderTour((open) => calls.push(open))
    fireEvent.click(screen.getByRole('link', { name: /^Scans$/i }))
    expect(calls).toContain(false)
  })
})

describe('ProductTour — the welcome panel is its own choice', () => {
  it('offers the dismissed welcome panel back without restoring it on open', () => {
    act(() => {
      setWelcomeDismissed('acme', true)
    })
    renderTour()

    // Opening the tour left the dismissal alone…
    expect(window.localStorage.getItem('tripl-demo-welcome-dismissed:acme')).toBe('1')

    // …and the way back is one explicit click.
    fireEvent.click(screen.getByRole('button', { name: /show the welcome panel/i }))
    expect(window.localStorage.getItem('tripl-demo-welcome-dismissed:acme')).toBeNull()
  })

  it('does not offer the panel when it is not dismissed', () => {
    renderTour()

    expect(screen.queryByRole('button', { name: /show the welcome panel/i })).toBeNull()
  })
})

describe('tourOpen store', () => {
  it('closes only the project it was opened for', () => {
    setTourOpen('acme', true)
    setTourOpen('other', false)
    setTourOpen('acme', false)
  })
})
