import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { MAIN_CONTENT_ID } from '@/components/landmarks'
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogTitle } from './alert-dialog'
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

  it.each(KINDS)('does not scroll to the main content after closing the %s', async kind => {
    render(<Page kind={kind} removeOpener />)
    const focus = vi.spyOn(screen.getByRole('main'), 'focus')
    press(screen.getByRole('button', { name: 'Open' }))
    escape()
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
    expect(focus).toHaveBeenCalledWith({ preventScroll: true })
  })

  it.each(['disabled', 'removed'] as const)(
    'moves to the main content when the opener is %s after focus came back',
    async fate => {
      function Row() {
        const [open, setOpen] = useState(false)
        const [deleting, setDeleting] = useState<'no' | 'disabled' | 'removed'>('no')
        return (
          <main id={MAIN_CONTENT_ID} tabIndex={-1}>
            {deleting !== 'removed' && (
              <button type="button" disabled={deleting === 'disabled'} onClick={() => setOpen(true)}>Open</button>
            )}
            <button type="button" onClick={() => setDeleting(fate)}>Finish</button>
            <Modal kind="alert dialog" open={open} onOpenChange={setOpen} />
          </main>
        )
      }
      render(<Row />)
      const opener = screen.getByRole('button', { name: 'Open' })
      press(opener)
      escape()
      await waitFor(() => expect(opener).toHaveFocus())
      // The mutation lands without the user moving focus.
      fireEvent.click(screen.getByRole('button', { name: 'Finish' }))
      await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
    },
  )

  describe('of a confirm inside a dialog that stays open', () => {
    type Fate = 'kept' | 'disabled' | 'removed'
    type When = 'as the confirm closes' | 'after focus came back'

    /** A page button opens the parent; its Clear button opens the confirm. */
    function Nested({ parent, fate, when, beside }: { parent: 'dialog' | 'sheet'; fate: Fate; when: When; beside: boolean }) {
      const [open, setOpen] = useState(false)
      const [asking, setAsking] = useState(false)
      const [now, setNow] = useState<Fate>('kept')
      const confirm = (
        <AlertDialog open={asking} onOpenChange={setAsking}>
          <AlertDialogContent>
            <AlertDialogTitle>Clear?</AlertDialogTitle>
            <AlertDialogDescription>Body</AlertDialogDescription>
            <AlertDialogAction onClick={() => { if (when === 'as the confirm closes') setNow(fate) }}>Confirm</AlertDialogAction>
          </AlertDialogContent>
        </AlertDialog>
      )
      const body = (
        <>
          {!beside && confirm}
          {now !== 'removed' && (
            <button type="button" disabled={now === 'disabled'} onClick={() => setAsking(true)}>Clear</button>
          )}
          <button type="button" onClick={() => setNow(fate)}>Finish</button>
        </>
      )
      return (
        <main id={MAIN_CONTENT_ID} tabIndex={-1}>
          <button type="button" onClick={() => setOpen(true)}>Edit row</button>
          {beside && confirm}
          {parent === 'dialog' ? (
            <Dialog open={open} onOpenChange={setOpen}>
              <DialogContent aria-describedby={undefined}><DialogTitle>Parent</DialogTitle>{body}</DialogContent>
            </Dialog>
          ) : (
            <Sheet open={open} onOpenChange={setOpen}>
              <SheetContent aria-describedby={undefined}><SheetTitle>Parent</SheetTitle>{body}</SheetContent>
            </Sheet>
          )}
        </main>
      )
    }

    async function confirmInside(props: Parameters<typeof Nested>[0]) {
      render(<Nested {...props} />)
      press(screen.getByRole('button', { name: 'Edit row' }))
      const parent = screen.getByRole('dialog', { name: 'Parent' })
      const clear = screen.getByRole('button', { name: 'Clear' })
      press(clear)
      press(await screen.findByRole('button', { name: 'Confirm' }))
      return { parent, clear }
    }

    const PARENTS = ['dialog', 'sheet'] as const
    const PLACES = [['inside', false], ['beside', true]] as const
    const CASES = PARENTS.flatMap(parent =>
      PLACES.flatMap(([place, beside]) =>
        (['disabled', 'removed'] as const).flatMap(fate =>
          (['as the confirm closes', 'after focus came back'] as const).map(when => ({ parent, place, beside, fate, when })),
        ),
      ),
    )

    it.each(CASES)('stays in the $parent when its opener is $fate $when (confirm rendered $place it)', async ({ parent, beside, fate, when }) => {
      const view = await confirmInside({ parent, beside, fate, when })
      if (when === 'after focus came back') {
        await waitFor(() => expect(view.clear).toHaveFocus())
        fireEvent.click(screen.getByRole('button', { name: 'Finish' }))
      }
      await waitFor(() => expect(view.parent).toHaveFocus())

      // The page button is still where the parent itself returns to.
      escape()
      await waitFor(() => expect(screen.getByRole('button', { name: 'Edit row' })).toHaveFocus())
    })

    it.each(PARENTS)('returns to its opener in the %s when that is still usable', async parent => {
      const { clear } = await confirmInside({ parent, beside: false, fate: 'kept', when: 'as the confirm closes' })
      await waitFor(() => expect(clear).toHaveFocus())
    })
  })

  it('returns to the opener after Discard closes a conditionally mounted dirty dialog', async () => {
    function Edit() {
      const [editing, setEditing] = useState(false)
      return (
        <main id={MAIN_CONTENT_ID} tabIndex={-1}>
          <button type="button" onClick={() => setEditing(true)}>Edit</button>
          {editing && (
            <Dialog open dirty onOpenChange={setEditing}>
              <DialogContent>
                <DialogTitle>Title</DialogTitle>
                <DialogDescription>Body</DialogDescription>
                <input aria-label="Name" />
              </DialogContent>
            </Dialog>
          )}
        </main>
      )
    }
    render(<Edit />)
    const opener = screen.getByRole('button', { name: 'Edit' })
    press(opener)
    screen.getByRole('textbox', { name: 'Name' }).focus()
    escape()
    press(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(opener).toHaveFocus())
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
