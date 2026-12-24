import { useState } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { ColumnFilter } from './ColumnFilter'

/** A parent whose value arrives after the keystroke, as a URL-held one does. */
function LateParent({ onChange }: { onChange: (v: string) => void }) {
  const [value, setValue] = useState('')
  const [outside, setOutside] = useState<string[]>([])
  return (
    <>
      <ColumnFilter
        label="Screen"
        type="text"
        value={value}
        onChange={(v) => {
          onChange(v)
          setOutside((sent) => [...sent, v])
        }}
      />
      {/* Delivers the oldest value still on its way. */}
      <button
        type="button"
        onClick={() => {
          const [first, ...rest] = outside
          if (first !== undefined) setValue(first)
          setOutside(rest)
        }}
      >
        Deliver
      </button>
      <button type="button" onClick={() => setValue('from-a-saved-view')}>
        Change outside
      </button>
    </>
  )
}

describe('ColumnFilter text box', () => {
  it('keeps what was typed while the value is still on its way', () => {
    const onChange = vi.fn()
    render(<LateParent onChange={onChange} />)
    fireEvent.click(screen.getByRole('button', { name: 'Filter Screen' }))
    const box = screen.getByPlaceholderText('Contains…')
    const deliver = screen.getByText('Deliver')

    fireEvent.change(box, { target: { value: 'c' } })
    expect(box).toHaveValue('c')
    fireEvent.change(box, { target: { value: 'ca' } })
    expect(box).toHaveValue('ca')
    expect(onChange).toHaveBeenLastCalledWith('ca')

    // The late echo of an earlier keystroke does not rewind the box.
    fireEvent.click(deliver)
    expect(box).toHaveValue('ca')
    fireEvent.click(deliver)
    expect(box).toHaveValue('ca')
  })

  it('takes a value changed from outside', () => {
    render(<LateParent onChange={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Filter Screen' }))
    const box = screen.getByPlaceholderText('Contains…')
    fireEvent.change(box, { target: { value: 'c' } })

    fireEvent.click(screen.getByText('Change outside'))

    expect(screen.getByPlaceholderText('Contains…')).toHaveValue('from-a-saved-view')
  })
})
