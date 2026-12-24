import { scrollBehavior } from '@/components/ui/scroll-behavior'
import { useCallback, useEffect, useRef } from 'react'

/** After the last layout change, how long the anchor keeps holding the target. */
const SETTLE_MS = 1500
/** The highlight's lifetime; matches the `section-flash` animation. */
const FLASH_MS = 1700
/** Hard cap on a hold, however long the page keeps loading. */
const MAX_HOLD_MS = 10_000
/** A smooth scroll's travel time, before a click's hold begins. */
const SMOOTH_MS = 700
/** Gestures that mean the reader took over the scroll position. They are
 *  listened for on the document: after a reload focus sits on the body, so a
 *  PageDown never reaches the scroller itself. */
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

const flashTimers = new WeakMap<HTMLElement, number>()

function flash(target: HTMLElement) {
  window.clearTimeout(flashTimers.get(target))
  target.removeAttribute('data-section-flash')
  // Force a reflow so a second jump to the same block restarts the animation.
  void target.offsetWidth
  target.setAttribute('data-section-flash', '')
  flashTimers.set(target, window.setTimeout(() => {
    target.removeAttribute('data-section-flash')
    flashTimers.delete(target)
  }, FLASH_MS))
}

function clearFlash(target: HTMLElement) {
  window.clearTimeout(flashTimers.get(target))
  flashTimers.delete(target)
  target.removeAttribute('data-section-flash')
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
 * While `isPending()` is true (the page's late queries are still loading) the
 * hold lasts past the quiet period, up to a hard cap. A click on the section
 * nav scrolls smoothly and then holds the same way.
 *
 * Starting a new anchor stops the old one.
 */
export function useSectionAnchor() {
  const stopRef = useRef<(() => void) | null>(null)

  const stop = useCallback(() => {
    stopRef.current?.()
    stopRef.current = null
  }, [])

  const anchor = useCallback(
    (
      getTarget: () => HTMLElement | null,
      options: { smooth?: boolean; isPending?: () => boolean } = {},
    ) => {
      stop()
      const target = getTarget()
      if (!target) return
      const scroller = scrollParent(target)
      const resolve = () => getTarget() ?? target
      const isPending = options.isPending ?? (() => false)
      flash(target)

      let settle: number | undefined
      let cap: number | undefined
      let start: number | undefined
      let observer: ResizeObserver | undefined
      const finish = () => {
        window.clearTimeout(settle)
        window.clearTimeout(cap)
        window.clearTimeout(start)
        observer?.disconnect()
        for (const name of USER_SCROLL_EVENTS) document.removeEventListener(name, finish)
      }
      // Only a new anchor or unmount cuts the highlight short; a finished hold
      // lets it play out.
      const teardown = () => {
        finish()
        clearFlash(target)
      }
      const arm = () => {
        window.clearTimeout(settle)
        settle = window.setTimeout(() => {
          // Quiet is not settled while the page's data is still on its way.
          if (isPending()) arm()
          else finish()
        }, SETTLE_MS)
      }
      const hold = () => {
        if (typeof ResizeObserver === 'undefined') return
        observer = new ResizeObserver(() => {
          alignTo(resolve(), scroller)
          arm()
        })
        // The scroll content grows as late blocks load; its first child is the
        // page wrapper, and the scroller itself covers a viewport resize.
        observer.observe(scroller)
        if (scroller.firstElementChild) observer.observe(scroller.firstElementChild)
        cap = window.setTimeout(finish, MAX_HOLD_MS)
        arm()
      }

      for (const name of USER_SCROLL_EVENTS) document.addEventListener(name, finish, { passive: true })
      stopRef.current = teardown
      if (options.smooth) {
        // A click on the section nav: one smooth scroll, then the same hold as
        // a landing, but only if the page is still loading.
        target.scrollIntoView?.({ behavior: scrollBehavior(), block: 'start' })
        if (isPending()) start = window.setTimeout(() => { alignTo(resolve(), scroller); hold() }, SMOOTH_MS)
        else arm()
        return
      }
      alignTo(target, scroller)
      hold()
    },
    [stop],
  )

  useEffect(() => stop, [stop])
  return { anchor, stop }
}
