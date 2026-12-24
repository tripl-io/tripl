import { StrictMode } from 'react'
import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useRequestScope } from './useRequestScope'

const setup = (wrapper?: typeof StrictMode) =>
  renderHook(({ scope }) => useRequestScope(scope), { initialProps: { scope: 'A' }, wrapper })

describe.each([
  ['', undefined],
  [' under StrictMode', StrictMode],
])('useRequestScope%s', (_, wrapper) => {
  it('keeps a ticket through re-renders in the same scope', () => {
    const { result, rerender } = setup(wrapper)
    const ticket = result.current.begin()
    rerender({ scope: 'A' })
    expect(ticket.isCurrent()).toBe(true)
  })

  it('expires a ticket on a newer request', () => {
    const { result } = setup(wrapper)
    const first = result.current.begin()
    const second = result.current.begin()
    expect(first.isCurrent()).toBe(false)
    expect(second.isCurrent()).toBe(true)
  })

  it('expires a ticket on cancel, and issues a good one after', () => {
    const { result } = setup(wrapper)
    const ticket = result.current.begin()
    result.current.cancel()
    expect(ticket.isCurrent()).toBe(false)
    expect(result.current.begin().isCurrent()).toBe(true)
  })

  it('expires a ticket when the scope changes, and does not revive it on return', () => {
    const { result, rerender } = setup(wrapper)
    const inA = result.current.begin()
    rerender({ scope: 'B' })
    expect(inA.isCurrent()).toBe(false)
    const inB = result.current.begin()
    expect(inB.isCurrent()).toBe(true)
    rerender({ scope: 'A' })
    expect(inA.isCurrent()).toBe(false)
    expect(inB.isCurrent()).toBe(false)
  })

  it('expires a ticket on unmount, one taken afterwards included', () => {
    const { result, unmount } = setup(wrapper)
    const ticket = result.current.begin()
    unmount()
    expect(ticket.isCurrent()).toBe(false)
    expect(result.current.begin().isCurrent()).toBe(false)
  })

  it('returns stable functions', () => {
    const { result, rerender } = setup(wrapper)
    const { begin, cancel } = result.current
    rerender({ scope: 'B' })
    expect(result.current.begin).toBe(begin)
    expect(result.current.cancel).toBe(cancel)
  })
})
