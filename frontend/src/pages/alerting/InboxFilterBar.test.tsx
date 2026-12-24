import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { InboxFilterBar } from './InboxFilterBar'
import type { InboxFilterState } from './inboxFilters'

const NO_FILTERS: InboxFilterState = {
  scope: '',
  scopeType: '',
  direction: '',
  firedFrom: '',
  firedTo: '',
}

describe('InboxFilterBar scope search', () => {
  // The page keeps the filters in the URL, so a commit comes back late.
  function renderBar() {
    const onChange = vi.fn<(next: InboxFilterState) => void>()
    const bar = (scope: string) => (
      <InboxFilterBar
        value={{ ...NO_FILTERS, scope }}
        onChange={onChange}
        status=""
        onStatusChange={() => {}}
        onClearAll={() => {}}
      />
    )
    const view = render(bar(''))
    const search = screen.getByRole('searchbox', { name: 'Search scopes' })
    act(() => search.focus())
    return { onChange, search, land: (scope: string) => view.rerender(bar(scope)) }
  }

  it('keeps a character typed while its own commit is landing', async () => {
    const { onChange, search, land } = renderBar()
    fireEvent.change(search, { target: { value: 'foo' } })
    await waitFor(() => expect(onChange).toHaveBeenCalledWith({ ...NO_FILTERS, scope: 'foo' }))

    fireEvent.change(search, { target: { value: 'foob' } })
    land('foo')

    expect(search).toHaveValue('foob')
  })

  it('takes a scope changed from outside while the box has focus', () => {
    const { search, land } = renderBar()

    land('checkout')

    expect(search).toHaveValue('checkout')
  })
})
