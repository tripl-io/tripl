import * as React from "react"
import { MAIN_CONTENT_ID } from "@/components/landmarks"
import { SETTINGS_CONTENT_ID } from "@/components/settings/landmarks"

/*
 * Where focus goes when a dialog closes. Radix returns it to the dialog's own
 * Trigger, but the app opens dialogs from state (`open={…}`, useConfirm), so
 * there is none and focus fell to <body>.
 */

/** The focused element, then the triggers of the menus and popovers it sits in. */
function openerChain(): HTMLElement[] {
  const chain: HTMLElement[] = []
  let element = document.activeElement as HTMLElement | null
  while (element && element !== document.body && chain.length < 5) {
    // A menu item is gone once its menu closes; only the menu's trigger stays.
    const menu = element.closest('[role="menu"]')
    if (menu) {
      element = document.getElementById(menu.getAttribute("aria-labelledby") ?? "")
      continue
    }
    chain.push(element)
    const layer = element.closest("[data-radix-popper-content-wrapper] > [id]")
    element = layer ? document.querySelector<HTMLElement>(`[aria-controls="${layer.id}"]`) : null
  }
  return chain
}

const NO_OPENER: HTMLElement[] = []

export const OpenerContext = React.createContext<HTMLElement[]>(NO_OPENER)

/**
 * For a dialog root: remembers what had focus in the render that opens it,
 * which is before a menu item or a replaced button leaves the page. The chain
 * of an enclosing dialog follows, for a confirm that closes together with it.
 */
export function useOpener(open: boolean | undefined): HTMLElement[] {
  const outer = React.useContext(OpenerContext)
  const [state, setState] = React.useState({ open: false, chain: NO_OPENER })
  if (Boolean(open) !== state.open) {
    setState({ open: Boolean(open), chain: open ? [...openerChain(), ...outer] : state.chain })
  }
  return state.chain
}

function contentLandmark(): HTMLElement | undefined {
  return [MAIN_CONTENT_ID, SETTINGS_CONTENT_ID]
    .map(id => document.getElementById(id))
    .find(element => element !== null) ?? undefined
}

/** The dialog still open on top of the page, once the one inside it has closed. */
function openModal(): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]')]
    // A popover has the same role.
    .filter(element => !element.closest("[data-radix-popper-content-wrapper]"))
    .at(-1)
}

/**
 * An open modal hides everything outside it from assistive technology, but
 * `focus()` still reaches there, behind the overlay. A popover opened from
 * inside the modal is not hidden, so containment would be the wrong test.
 */
function isBehind(modal: HTMLElement | undefined, element: HTMLElement): boolean {
  return modal !== undefined && element.closest('[aria-hidden="true"]') !== null
}

// Both regions are tall; landing on one must not scroll it.
function focusContent() {
  const target = openModal() ?? contentLandmark()
  target?.focus({ preventScroll: true })
}

/**
 * A confirmed delete disables the row's trigger and then removes it, after
 * focus was already returned there. Watches until something else takes focus.
 */
function keepFocusOffBody(opener: HTMLElement) {
  const stop = () => {
    observer.disconnect()
    document.removeEventListener("focusin", stop)
  }
  const observer = new MutationObserver(() => {
    if (opener.isConnected && !opener.matches(":disabled")) return
    stop()
    const current = document.activeElement
    if (!current || current === document.body || current === opener) focusContent()
  })
  observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["disabled"] })
  document.addEventListener("focusin", stop)
}

/**
 * The `onCloseAutoFocus` of a dialog's content. Call it in a component that
 * mounts only while the dialog is open. The caller's own handler wins when it
 * prevents the default.
 */
export function useFocusReturn(onCloseAutoFocus?: (event: Event) => void) {
  const fromRoot = React.useContext(OpenerContext)
  // An uncontrolled root cannot say when it opens; the content's first render can.
  const [atMount] = React.useState(openerChain)
  return (event: Event) => {
    onCloseAutoFocus?.(event)
    if (event.defaultPrevented) return
    // Something else already took focus (another dialog, the next page).
    const current = document.activeElement
    if (current && current !== document.body) {
      event.preventDefault()
      return
    }
    const modal = openModal()
    for (const element of [...fromRoot, ...atMount]) {
      if (!element.isConnected || isBehind(modal, element)) continue
      element.focus()
      if (document.activeElement === element) {
        event.preventDefault()
        keepFocusOffBody(element)
        return
      }
    }
    focusContent()
    if (document.activeElement !== document.body) event.preventDefault()
  }
}
