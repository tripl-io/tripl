import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ReviewQueueNote } from './ReviewQueueNote'

describe('ReviewQueueNote', () => {
  it('says what moves an event out of the queue and what only marks it', () => {
    render(<ReviewQueueNote />)
    const note = screen.getByTestId('review-queue-note')
    expect(note).toHaveTextContent('Set status')
    expect(note).toHaveTextContent('Mark as verified')
    expect(note).toHaveTextContent(/keeps it here/)
  })
})
