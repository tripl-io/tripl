import { fireEvent, render, screen } from '@testing-library/react'
import { Inbox } from 'lucide-react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { InfoTip } from '@/components/info-tip'
import { TermHint } from '@/components/term-hint'
import { DialogFormFooter } from '@/components/forms/DialogFormFooter'
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog'
import { TableScroll } from '@/components/ui/table'
import { ReadOnlyNotice, StaleDataNotice, StateIconWell, readOnlyCopy } from '@/components/states'
import { DashedNote, InlineEmpty } from './dashed-note'
import { DisclosureChevron } from './disclosure-chevron'
import { InlineAlert } from './inline-alert'
import { PageContainer } from './page-container'
import { SelectionBar } from './selection-bar'

describe('InfoTip and TermHint', () => {
  it('names the tip briefly and keeps the full help as the tooltip', () => {
    render(<InfoTip help="A long explanation of the figure." />)
    expect(screen.getByRole('button', { name: 'More information' })).toBeInTheDocument()
  })

  it('takes a custom short label', () => {
    render(<InfoTip help="x" label="About coverage" />)
    expect(screen.getByRole('button', { name: 'About coverage' })).toBeInTheDocument()
  })

  it('shares the trigger look between InfoTip and TermHint', () => {
    render(
      <MemoryRouter>
        <InfoTip help="x" />
        <TermHint slug="demo" term="Coverage" />
      </MemoryRouter>,
    )
    const button = screen.getByRole('button', { name: 'More information' })
    const link = screen.getByRole('link', { name: /What is Coverage/ })
    expect(link.className).toBe(button.className)
  })

  it('reads the TermHint definition from the glossary when none is given', async () => {
    render(
      <MemoryRouter>
        <TermHint slug="demo" term="Coverage" />
      </MemoryRouter>,
    )
    const link = screen.getByRole('link', { name: /What is Coverage/ })
    fireEvent.focus(link)
    expect((await screen.findAllByText('The share of active planned events marked implemented.')).length).toBeGreaterThan(0)
  })
})

describe('notes and alerts', () => {
  it('DashedNote and InlineEmpty render their text', () => {
    render(
      <>
        <DashedNote>Add a rule to start.</DashedNote>
        <InlineEmpty>No destinations yet.</InlineEmpty>
      </>,
    )
    expect(screen.getByText('Add a rule to start.').className).toContain('border-dashed')
    expect(screen.getByText('No destinations yet.')).toBeInTheDocument()
  })

  it('InlineAlert announces errors as alerts and other tones as status', () => {
    const { rerender } = render(<InlineAlert>Could not save.</InlineAlert>)
    expect(screen.getByRole('alert')).toHaveTextContent('Could not save.')
    rerender(
      <InlineAlert tone="warning" title="Heads up">
        Check it.
      </InlineAlert>,
    )
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByRole('status')).toHaveTextContent('Heads up')
  })

  it('DisclosureChevron turns when open', () => {
    const { rerender, container } = render(<DisclosureChevron open={false} />)
    expect(container.querySelector('svg')?.getAttribute('class')).not.toContain(' rotate-180')
    rerender(<DisclosureChevron open />)
    expect(container.querySelector('svg')?.getAttribute('class')).toContain('rotate-180')
  })
})

describe('layout primitives', () => {
  it('PageContainer caps narrow and default widths, leaves wide open', () => {
    const { rerender, container } = render(<PageContainer width="narrow" />)
    expect(container.firstElementChild?.className).toContain('max-w-[880px]')
    rerender(<PageContainer width="default" />)
    expect(container.firstElementChild?.className).toContain('max-w-[1100px]')
    rerender(<PageContainer width="wide" />)
    expect(container.firstElementChild?.className).not.toContain('max-w-')
  })

  it('TableScroll scrolls sideways and can be bordered', () => {
    const { container } = render(<TableScroll bordered />)
    expect(container.firstElementChild?.className).toContain('overflow-x-auto')
    expect(container.firstElementChild?.className).toContain('border')
  })

  it('SelectionBar shows the count and hides at zero', () => {
    const { rerender } = render(
      <SelectionBar selectedCount={3}>
        <button type="button">Delete</button>
      </SelectionBar>,
    )
    expect(screen.getByRole('region', { name: 'Bulk actions' })).toHaveTextContent('3 selected')
    rerender(
      <SelectionBar selectedCount={0}>
        <button type="button">Delete</button>
      </SelectionBar>,
    )
    expect(screen.queryByRole('region')).toBeNull()
  })
})

describe('state primitives', () => {
  it('StateIconWell keys size and tone', () => {
    const { container, rerender } = render(<StateIconWell icon={Inbox} size="sm" />)
    expect(container.firstElementChild).toHaveAttribute('data-size', 'sm')
    rerender(<StateIconWell icon={Inbox} tone="danger" />)
    expect(container.firstElementChild).toHaveAttribute('data-tone', 'danger')
  })

  it('StaleDataNotice offers Retry', () => {
    const onRetry = vi.fn()
    render(<StaleDataNotice onRetry={onRetry} />)
    expect(screen.getByRole('status')).toHaveTextContent('Refresh failed. Showing older data.')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(onRetry).toHaveBeenCalled()
  })

  it('ReadOnlyNotice carries its own margin, with permission copy helpers', () => {
    render(<ReadOnlyNotice>{readOnlyCopy('owner', 'change roles')}</ReadOnlyNotice>)
    const note = screen.getByRole('note')
    expect(note).toHaveTextContent('Only owners can change roles.')
    expect(note.className).toContain('mb-4')
    expect(readOnlyCopy('editor')).toBe('Only editors and owners can make changes here.')
  })
})

describe('DialogFormFooter', () => {
  function renderFooter(props: Partial<React.ComponentProps<typeof DialogFormFooter>> = {}) {
    const onCancel = vi.fn()
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>T</DialogTitle>
          <DialogFormFooter onCancel={onCancel} {...props} />
        </DialogContent>
      </Dialog>,
    )
    return onCancel
  }

  it('has an outline Cancel and a Save primary by default', () => {
    const onCancel = renderFooter()
    const cancel = screen.getByRole('button', { name: 'Cancel' })
    expect(cancel.getAttribute('data-variant') ?? cancel.className).toContain('outline')
    expect(screen.getByRole('button', { name: 'Save' })).toHaveAttribute('type', 'submit')
    fireEvent.click(cancel)
    expect(onCancel).toHaveBeenCalled()
  })

  it('shows a pending label and disables both while pending', () => {
    renderFooter({ submitLabel: 'Create rule', pending: true })
    expect(screen.getByRole('button', { name: 'Saving…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled()
  })

  it('asks before Cancel throws away a dirty dialog, like Escape does', () => {
    const onCancel = vi.fn()
    render(
      <Dialog open dirty>
        <DialogContent>
          <DialogTitle>T</DialogTitle>
          <DialogFormFooter onCancel={onCancel} />
        </DialogContent>
      </Dialog>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onCancel).not.toHaveBeenCalled()
    expect(screen.getByText(/leave without saving/i)).toBeInTheDocument()
  })
})
