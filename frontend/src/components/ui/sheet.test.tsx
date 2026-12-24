import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Sheet, SheetContent, SheetDescription, SheetTitle } from './sheet'

const added: Element[] = []
afterEach(() => added.splice(0).forEach(node => node.remove()))

function renderSheet() {
  const onOpenChange = vi.fn()
  render(
    <Sheet open onOpenChange={onOpenChange}>
      <SheetContent>
        <SheetTitle>History</SheetTitle>
        <SheetDescription>Versions</SheetDescription>
      </SheetContent>
    </Sheet>,
  )
  return onOpenChange
}

/** A press and click on a plain node in the body, after Radix starts listening. */
async function pressOutside(attribute?: string) {
  const node = document.createElement('div')
  if (attribute) node.setAttribute(attribute, '')
  node.style.pointerEvents = 'auto'
  document.body.appendChild(node)
  added.push(node)
  await new Promise(resolve => setTimeout(resolve, 0))
  fireEvent.pointerDown(node, { button: 0, pointerType: 'mouse' })
  fireEvent.click(node)
}

describe('Sheet', () => {
  it('stays open for a press on the demo guide', async () => {
    const onOpenChange = renderSheet()
    await pressOutside('data-demo-guide')
    expect(onOpenChange).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: 'History' })).toBeInTheDocument()
  })

  it('closes for a press anywhere else outside', async () => {
    const onOpenChange = renderSheet()
    await pressOutside()
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })
})
