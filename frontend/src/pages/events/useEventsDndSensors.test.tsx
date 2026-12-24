import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useEventsDndSensors } from './useEventsDndSensors'

describe('useEventsDndSensors', () => {
  it('returns the same sensors on every render, so sortable rows do not re-render', () => {
    const { result, rerender } = renderHook(() => useEventsDndSensors())
    const first = result.current
    rerender()
    expect(result.current).toBe(first)
  })
})
