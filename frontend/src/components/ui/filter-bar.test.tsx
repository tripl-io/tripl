import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { FilterBar, FilterSearch, FilterSelect } from './filter-bar'

const STATUS_OPTIONS = [
  { value: 'live', label: 'live' },
  { value: 'draft', label: 'draft' },
]

function renderBar({ status = 'any', onClear = vi.fn() } = {}) {
  render(
    <FilterBar count="42 events" active={status !== 'any'} onClear={onClear}>
      <FilterSearch things="events" value="" onValueChange={() => {}} />
      <FilterSelect label="Status" value={status} onValueChange={() => {}} options={STATUS_OPTIONS} />
    </FilterBar>,
  )
  return { onClear }
}

describe('FilterBar', () => {
  it('names the search box after its things and focuses it on "/"', () => {
    renderBar()
    const search = screen.getByRole('searchbox', { name: 'Search events' })
    expect(search).toHaveAttribute('placeholder', 'Search events…')

    fireEvent.keyDown(document.body, { key: '/' })
    expect(search).toHaveFocus()
  })

  it('shows an unset filter as a quiet "Label: Any" chip and no clear link', () => {
    renderBar()
    // Capitalized by default, so every list page reads the same without
    // passing its own `anyLabel`.
    const chip = screen.getByRole('combobox', { name: 'Status filter: Any' })
    expect(chip).toHaveTextContent('Status:Any')
    expect(chip).toHaveClass('border-dashed')
    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull()
    expect(screen.getByText('42 events')).toBeInTheDocument()
  })

  it('marks a set filter and offers "Clear filters"', () => {
    const { onClear } = renderBar({ status: 'live' })
    const chip = screen.getByRole('combobox', { name: 'Status filter: live' })
    expect(chip).toHaveTextContent('Status:live')
    expect(chip).toHaveClass('bg-accent-soft')
    expect(chip).not.toHaveClass('border-dashed')

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(onClear).toHaveBeenCalledTimes(1)
  })

  it('keeps the count live region mounted before there is a count', () => {
    const { rerender } = render(
      <FilterBar>
        <FilterSearch things="events" value="" onValueChange={() => {}} />
      </FilterBar>,
    )
    const region = document.querySelector('[data-slot="filter-bar"] [aria-live="polite"]')
    expect(region).toBeInTheDocument()
    expect(region).toBeEmptyDOMElement()

    rerender(
      <FilterBar count="3 events">
        <FilterSearch things="events" value="" onValueChange={() => {}} />
      </FilterBar>,
    )
    expect(document.querySelector('[data-slot="filter-bar"] [aria-live="polite"]')).toBe(region)
    expect(region).toHaveTextContent('3 events')
  })
})

describe('FilterBar below 640px', () => {
  const realMatchMedia = window.matchMedia

  function installNarrow() {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: (query: string) => ({
        matches: query.includes('max-width: 639'),
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }),
    })
  }

  afterEach(() => {
    Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: realMatchMedia })
  })

  it('folds the chips into a "Filters (n)" sheet and keeps the search in the row', () => {
    installNarrow()
    const onClear = vi.fn()
    render(
      <FilterBar count="42 events" active onClear={onClear}>
        <FilterSearch things="events" value="" onValueChange={() => {}} />
        <FilterSelect label="Status" value="live" onValueChange={() => {}} options={STATUS_OPTIONS} />
        <FilterSelect label="Kind" value="any" onValueChange={() => {}} options={STATUS_OPTIONS} />
      </FilterBar>,
    )

    expect(screen.getByRole('searchbox', { name: 'Search events' })).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).toBeNull()
    // Only the set chip counts.
    const trigger = screen.getByRole('button', { name: 'Filters (1)' })

    fireEvent.click(trigger)
    const sheet = screen.getByRole('dialog', { name: 'Filters' })
    expect(within(sheet).getByRole('combobox', { name: 'Status filter: live' })).toBeInTheDocument()
    expect(within(sheet).getByRole('combobox', { name: 'Kind filter: Any' })).toBeInTheDocument()
    expect(within(sheet).getByText('42 events')).toBeInTheDocument()

    fireEvent.click(within(sheet).getByRole('button', { name: 'Clear filters' }))
    expect(onClear).toHaveBeenCalledTimes(1)
    fireEvent.click(within(sheet).getByRole('button', { name: 'Done' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('shows no Filters button when there is nothing to fold', () => {
    installNarrow()
    render(
      <FilterBar>
        <FilterSearch things="events" value="" onValueChange={() => {}} />
      </FilterBar>,
    )
    expect(screen.queryByRole('button', { name: /^Filters/ })).toBeNull()
  })

  it('renders the chips in place on a wide screen', () => {
    renderBar({ status: 'live' })
    expect(screen.getByRole('combobox', { name: 'Status filter: live' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Filters/ })).toBeNull()
  })
})

describe('FilterSearch', () => {
  /** A caller whose value lags the keystroke, like one held in the URL. */
  function Lagging({ onValue }: { onValue: (value: string) => void }) {
    const [value, setValue] = useState('')
    return (
      <FilterSearch
        things="events"
        value={value}
        onValueChange={(next) => {
          onValue(next)
          setTimeout(() => setValue(next), 50)
        }}
      />
    )
  }

  it('keeps what is typed while the caller catches up', async () => {
    const onValue = vi.fn()
    render(<Lagging onValue={onValue} />)
    const search = screen.getByRole('searchbox', { name: 'Search events' })
    act(() => search.focus())
    fireEvent.change(search, { target: { value: 'a' } })
    fireEvent.change(search, { target: { value: 'au' } })
    expect(search).toHaveValue('au')
    // The echo of "a" arrives after "au" was typed, and must not undo it.
    await act(() => new Promise((resolve) => setTimeout(resolve, 80)))
    expect(search).toHaveValue('au')
    expect(onValue).toHaveBeenLastCalledWith('au')
  })

  it('takes a value set from outside while the box has focus', () => {
    const { rerender } = render(<FilterSearch things="events" value="sign" onValueChange={() => {}} />)
    const search = screen.getByRole('searchbox', { name: 'Search events' })
    act(() => search.focus())
    // Back, with the cursor still in the box.
    rerender(<FilterSearch things="events" value="checkout" onValueChange={() => {}} />)
    expect(search).toHaveValue('checkout')
    fireEvent.blur(search)
    expect(search).toHaveValue('checkout')
  })

  it('takes an outside value equal to one typed earlier and already applied', () => {
    function Applied({ outside }: { outside?: string }) {
      const [value, setValue] = useState('')
      const [seenOutside, setSeenOutside] = useState(outside)
      if (outside !== seenOutside) {
        setSeenOutside(outside)
        setValue(outside ?? '')
      }
      return <FilterSearch things="events" value={value} onValueChange={setValue} />
    }
    const { rerender } = render(<Applied />)
    const search = screen.getByRole('searchbox', { name: 'Search events' })
    act(() => search.focus())
    fireEvent.change(search, { target: { value: 'a' } })
    fireEvent.change(search, { target: { value: 'au' } })
    rerender(<Applied outside="a" />)
    expect(search).toHaveValue('a')
  })

  it('takes a value set from outside once focus is elsewhere', () => {
    const { rerender } = render(<FilterSearch things="events" value="sign" onValueChange={() => {}} />)
    const search = screen.getByRole('searchbox', { name: 'Search events' })
    expect(search).toHaveValue('sign')
    // "Clear filters" has focus, not the box.
    rerender(<FilterSearch things="events" value="" onValueChange={() => {}} />)
    expect(search).toHaveValue('')
  })
})
