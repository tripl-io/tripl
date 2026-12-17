import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { TooltipProvider } from '@/components/ui/tooltip'
import { termAnchor } from '@/lib/glossary'
import { TermHint } from './term-hint'
import { TERM_HINTS } from '@/lib/termHints'

describe('TermHint', () => {
  it('links the term to its row in the Concepts glossary', () => {
    render(
      <TooltipProvider>
        <MemoryRouter>
          <TermHint slug="demo" term="Fact tables" definition="A warehouse table a metric reads." />
        </MemoryRouter>
      </TooltipProvider>,
    )

    expect(screen.getByRole('link', { name: 'What is Fact tables? Open in Concepts' })).toHaveAttribute(
      'href',
      '/p/demo/concepts#term-fact-tables',
    )
  })

  it('has a glossary definition for every preset', () => {
    for (const hint of Object.values(TERM_HINTS)) {
      expect(hint.definition.length).toBeGreaterThan(10)
    }
  })

  it('spells every preset as the glossary does, so its anchor resolves', () => {
    expect(Object.values(TERM_HINTS).map((hint) => termAnchor(hint.term))).toEqual([
      'term-scans',
      'term-fact-tables',
      'term-reconciliation',
      'term-coverage',
      'term-scopes',
    ])
  })
})
