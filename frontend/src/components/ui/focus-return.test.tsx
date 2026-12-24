import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { MAIN_CONTENT_ID } from '@/components/landmarks'
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogTitle } from './alert-dialog'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from './dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from './dropdown-menu'
import { Sheet, SheetContent, SheetDescription, SheetTitle } from './sheet'

type Kind = 'dialog' | 'alert dialog' | 'sheet'

function Modal({ kind, open, onOpenChange }: { kind: Kind; open: boolean; onOpenChange: (open: boolean) => void }) {
  if (kind === 'alert dialog') {
    return (
      <AlertDialog open={open} onOpenChange={onOpenChange}>
        <AlertDialogContent>
          <AlertDialogTitle>Title</AlertDialogTitle>
          <AlertDialogDescription>Body</AlertDialogDescription>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
        </AlertDialogContent>
      </AlertDialog>
    )
  }
  if (kind === 'sheet') {
    return (
      <Sheet open={open} onOpenChange={onOpenChange}>
        <SheetContent>
          <SheetTitle>Title</SheetTitle>
          <SheetDescription>Body</SheetDescription>
        </SheetContent>
      </Sheet>
    )
  }
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogTitle>Title</DialogTitle>
        <DialogDescription>Body</DialogDescription>
      </DialogContent>
    </Dialog>
  )
}

/** A page that opens its modal from state, the way the app does. */
function Page({ kind, removeOpener = false, fromMenu = false }: { kind: Kind; removeOpener?: boolean; fromMenu?: boolean }) {
  const [open, setOpen] = useState(false)
  const [removed, setRemoved] = useState(false)
  const show = () => {
    setOpen(true)
    if (removeOpener) setRemoved(true)
  }
  return (
    <main id={MAIN_CONTENT_ID} tabIndex={-1}>
      {!removed && !fromMenu && <button type="button" onClick={show}>Open</button>}
      {fromMenu && (
        <DropdownMenu>
          <DropdownMenuTrigger>Row actions</DropdownMenuTrigger>
          <DropdownMenuContent>
            <DropdownMenuItem onSelect={show}>Delete</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      <Modal kind={kind} open={open} onOpenChange={setOpen} />
    </main>
  )
}

const KINDS: Kind[] = ['dialog', 'alert dialog', 'sheet']

// fireEvent.click moves no focus, a real press does.
function press(element: HTMLElement) {
  element.focus()
  fireEvent.click(element)
}

const escape = () => fireEvent.keyDown(document.activeElement!, { key: 'Escape' })

describe('focus after closing a modal opened from state', () => {
  it.each(KINDS)('returns to the button that opened the %s', async kind => {
    render(<Page kind={kind} />)
    const opener = screen.getByRole('button', { name: 'Open' })
    press(opener)
    escape()
    await waitFor(() => expect(opener).toHaveFocus())
  })

  it.each(KINDS)('goes to the main content when the opener of the %s is gone', async kind => {
    render(<Page kind={kind} removeOpener />)
    press(screen.getByRole('button', { name: 'Open' }))
    escape()
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
  })

  it.each(KINDS)('returns to the menu trigger when a menu item opened the %s', async kind => {
    render(<Page kind={kind} fromMenu />)
    const trigger = screen.getByRole('button', { name: 'Row actions' })
    trigger.focus()
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const item = await screen.findByRole('menuitem', { name: 'Delete' })
    item.focus()
    fireEvent.keyDown(item, { key: 'Enter' })
    await screen.findByText('Body')
    escape()
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('leaves the caller in charge when it prevents the default', async () => {
    function Own() {
      const [open, setOpen] = useState(false)
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>Open</button>
          <button type="button" id="elsewhere">Elsewhere</button>
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogContent
              onCloseAutoFocus={event => {
                event.preventDefault()
                document.getElementById('elsewhere')?.focus()
              }}
            >
              <DialogTitle>Title</DialogTitle>
              <DialogDescription>Body</DialogDescription>
            </DialogContent>
          </Dialog>
        </>
      )
    }
    render(<Own />)
    press(screen.getByRole('button', { name: 'Open' }))
    escape()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Elsewhere' })).toHaveFocus())
  })
})
