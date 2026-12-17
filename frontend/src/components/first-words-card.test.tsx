import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it } from 'vitest'
import { AuthContext, type AuthContextValue } from '@/components/auth-context'
import { FirstWordsCard } from './first-words-card'

const auth = { user: { id: 'u1' } } as unknown as AuthContextValue

function renderCard() {
  return render(
    <MemoryRouter>
      <AuthContext.Provider value={auth}>
        <FirstWordsCard slug="demo" />
      </AuthContext.Provider>
    </MemoryRouter>,
  )
}

afterEach(() => {
  cleanup()
  localStorage.clear()
})

describe('FirstWordsCard', () => {
  it('lists the six words, each linking to its Concepts row', () => {
    renderCard()
    expect(screen.getByRole('link', { name: 'Incident' })).toHaveAttribute(
      'href',
      expect.stringContaining('/concepts#term-incident'),
    )
    expect(screen.getAllByRole('listitem')).toHaveLength(6)
  })

  it('stays closed after being dismissed, per user', () => {
    const first = renderCard()
    fireEvent.click(screen.getByRole('button', { name: 'Hide the six words' }))
    expect(screen.queryByText('Start with six words')).not.toBeInTheDocument()
    first.unmount()
    renderCard()
    expect(screen.queryByText('Start with six words')).not.toBeInTheDocument()
  })
})
