import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MentionComposer } from './mention-composer'

const CANDIDATES = ['Ana', 'Anton', 'Anya'].map((name, index) => ({
  userId: `user-${index}`,
  name,
  email: `${name.toLowerCase()}@example.com`,
}))

function Harness() {
  const [value, setValue] = useState('')
  return (
    <MentionComposer id="body" value={value} onChange={setValue} onSubmit={() => {}} candidates={CANDIDATES} />
  )
}

describe('MentionComposer', () => {
  const original = Element.prototype.scrollIntoView
  afterEach(() => {
    Element.prototype.scrollIntoView = original
  })

  it('scrolls the highlighted member into view as the arrows move', () => {
    const scrolled: string[] = []
    Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
      scrolled.push(this.textContent ?? '')
    })
    render(<Harness />)
    const box = screen.getByRole('textbox')
    fireEvent.change(box, { target: { value: '@an', selectionStart: 3 } })
    fireEvent.keyDown(box, { key: 'ArrowDown' })
    fireEvent.keyDown(box, { key: 'ArrowDown' })

    expect(scrolled.at(-1)).toBe(screen.getAllByRole('option')[2]?.textContent)
  })
})
