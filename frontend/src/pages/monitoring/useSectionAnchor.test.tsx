import { act, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSectionAnchor } from './useSectionAnchor'

let resizeCallback: (() => void) | null = null
let disconnected = false

class FakeResizeObserver {
  constructor(callback: () => void) {
    resizeCallback = callback
  }
  observe() {}
  disconnect() {
    disconnected = true
  }
}

function Harness({ onReady }: { onReady: (anchor: ReturnType<typeof useSectionAnchor>['anchor']) => void }) {
  const { anchor } = useSectionAnchor()
  onReady(anchor)
  return (
    <div data-testid="scroller" style={{ overflowY: 'auto' }}>
      <div>
        <div data-testid="target" />
      </div>
    </div>
  )
}

describe('useSectionAnchor', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    resizeCallback = null
    disconnected = false
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  function setup(initialTop: { value: number }) {
    let anchor!: ReturnType<typeof useSectionAnchor>['anchor']
    const view = render(<Harness onReady={a => { anchor = a }} />)
    const scroller = view.getByTestId('scroller')
    const target = view.getByTestId('target')
    let scrollTop = 0
    Object.defineProperty(scroller, 'scrollTop', {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => { scrollTop = value },
    })
    scroller.getBoundingClientRect = () => ({ top: 0 }) as DOMRect
    // The target sits `initialTop.value` below the scroller's top, less what is already scrolled.
    target.getBoundingClientRect = () => ({ top: initialTop.value - scroller.scrollTop }) as DOMRect
    return { anchor, scroller, target }
  }

  it('re-aligns the target when content above it grows after the first jump', () => {
    const top = { value: 400 }
    const { anchor, scroller, target } = setup(top)
    anchor(() => target)
    expect(scroller.scrollTop).toBe(400)
    expect(target).toHaveAttribute('data-section-flash')

    // A late block (chart, signal) loads above the target.
    top.value = 700
    act(() => resizeCallback?.())
    expect(scroller.scrollTop).toBe(700)
  })

  it('lets go once the reader scrolls, and does not fight them afterwards', () => {
    const top = { value: 400 }
    const { anchor, scroller, target } = setup(top)
    anchor(() => target)
    scroller.dispatchEvent(new Event('wheel'))
    expect(disconnected).toBe(true)
    expect(scroller.scrollTop).toBe(400)
  })

  it('stops holding the target after the layout has been quiet', () => {
    const top = { value: 400 }
    const { anchor, target } = setup(top)
    anchor(() => target)
    act(() => { vi.advanceTimersByTime(2000) })
    expect(disconnected).toBe(true)
  })

  it('scrolls smoothly without observing for an explicit click', () => {
    const top = { value: 400 }
    const { anchor, target } = setup(top)
    const scrollIntoView = vi.fn()
    target.scrollIntoView = scrollIntoView
    anchor(() => target, { smooth: true })
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' })
    expect(resizeCallback).toBeNull()
  })
})
