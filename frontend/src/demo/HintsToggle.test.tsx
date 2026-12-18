import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { HintsToggle } from './HintsToggle'

describe('HintsToggle — the labels are locked', () => {
  it('reads "Hide hints" while hints show and mutes on click', () => {
    const onMute = vi.fn()
    const onUnmute = vi.fn()
    render(<HintsToggle muted={false} onMute={onMute} onUnmute={onUnmute} />)

    fireEvent.click(screen.getByRole('button', { name: 'Hide hints' }))
    expect(onMute).toHaveBeenCalledTimes(1)
    expect(onUnmute).not.toHaveBeenCalled()
  })

  it('reads "Show hints" once muted and unmutes on click', () => {
    const onMute = vi.fn()
    const onUnmute = vi.fn()
    render(<HintsToggle muted onMute={onMute} onUnmute={onUnmute} />)

    fireEvent.click(screen.getByRole('button', { name: 'Show hints' }))
    expect(onUnmute).toHaveBeenCalledTimes(1)
    expect(onMute).not.toHaveBeenCalled()
  })
})
