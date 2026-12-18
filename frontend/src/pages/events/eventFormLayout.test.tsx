import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { EvFormDisabledContext } from './evFieldContext'
import { SelectControl } from './eventFormLayout'

const OPTIONS = [
  { value: 'a', label: 'A' },
  { value: 'b', label: 'B' },
]

describe('SelectControl in the read-only view', () => {
  it('takes the dashed, disabled look when the form is locked', () => {
    render(
      <EvFormDisabledContext.Provider value>
        <SelectControl id="s" value="a" onChange={() => {}} options={OPTIONS} />
      </EvFormDisabledContext.Provider>,
    )
    const select = screen.getByRole('combobox')
    expect(select).toBeDisabled()
    expect(select.style.border).toContain('dashed')
  })

  it('stays live in an editable form', () => {
    render(<SelectControl id="s" value="a" onChange={() => {}} options={OPTIONS} />)
    expect(screen.getByRole('combobox')).toBeEnabled()
  })
})
