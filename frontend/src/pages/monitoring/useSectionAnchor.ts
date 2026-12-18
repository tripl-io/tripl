import { useCallback, useEffect, useRef } from 'react'

/** After the last layout change, how long the anchor keeps holding the target. */
const SETTLE_MS = 1500
/** The highlight's lifetime; matches the `section-flash` animation. */
const FLASH_MS = 1700
/** Gestures that mean the reader took over the scroll position. */
const USER_SCROLL_EVENTS = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const

function scrollParent(element: HTMLElement): HTMLElement {
  for (let node = element.parentElement; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node)
    if (overflowY === 'auto' || overflowY === 'scroll') return node
  }
  return (document.scrollingElement as HTMLElement | null) ?? document.documentElement
}

/** Put the target's top at the scroller's top, less the target's scroll margin. */
function alignTo(target: HTMLElement, scroller: HTMLElement) {
  const margin = Number.parseFloat(getComputedStyle(target).scrollMarginTop) || 0
  const rootEdge = scroller === document.scrollingElement || scroller === document.documentElement
    ? 0
    : scroller.getBoundingClientRect().top
  const delta = target.getBoundingClientRect().top - rootEdge - margin
  if (Math.abs(delta) >= 1) scroller.scrollTop += delta
}

function flash(target: HTMLElement) {
  target.removeAttribute('data-section-flash')
  // Force a reflow so a second jump to the same block restarts the animation.
  void target.offsetWidth
  target.setAttribute('data-section-flash', '')
  window.setTimeout(() => target.removeAttribute('data-section-flash'), FLASH_MS)
}

/**
 * Lands the page on a section and keeps it there while the page is still
 * loading. A deep link scrolls once the event has painted, but the charts, the
 * signal and the side cards arrive afterwards and push the target away from
 * where it was put (the Fields table ended mid-screen and the section at the
 * bottom edge). So the anchor re-aligns on every layout change of the scroll
 * content, and lets go after the layout has been quiet for a moment or as soon
 * as the reader scrolls, so it never fights them.
 *
 * `anchor` returns a stop function; starting a new anchor stops the old one.
 */
export function useSectionAnchor() {
  const stopRef = useRef<(() => void) | null>(null)

  const stop = useCallback(() => {
    stopRef.current?.()
    stopRef.current = null
  }, [])

  const anchor = useCallback(
    (getTarget: () => HTMLElement | null, options: { smooth?: boolean } = {}) => {
      stop()
      const target = getTarget()
      if (!target) return
      const scroller = scrollParent(target)
      const resolve = () => getTarget() ?? target
      flash(target)
      // A click on the section nav: the page is loaded, so one smooth scroll
      // does it. A landing (deep link, reload) holds the target while it loads.
      if (options.smooth) {
        target.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
        return
      }
      alignTo(target, scroller)
      if (typeof ResizeObserver === 'undefined') return

      let settle: number | undefined
      const finish = () => {
        window.clearTimeout(settle)
        observer.disconnect()
        for (const name of USER_SCROLL_EVENTS) scroller.removeEventListener(name, finish)
        if (stopRef.current === finish) stopRef.current = null
      }
      const arm = () => {
        window.clearTimeout(settle)
        settle = window.setTimeout(finish, SETTLE_MS)
      }
      const observer = new ResizeObserver(() => {
        alignTo(resolve(), scroller)
        arm()
      })
      // The scroll content grows as late blocks load; its first child is the
      // page wrapper, and the scroller itself covers a viewport resize.
      observer.observe(scroller)
      if (scroller.firstElementChild) observer.observe(scroller.firstElementChild)
      for (const name of USER_SCROLL_EVENTS) scroller.addEventListener(name, finish, { passive: true })
      arm()
      stopRef.current = finish
    },
    [stop],
  )

  useEffect(() => stop, [stop])
  return { anchor, stop }
}
