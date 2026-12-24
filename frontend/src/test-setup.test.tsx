import { render } from '@testing-library/react'
import { useEffect } from 'react'
import { describe, it } from 'vitest'

function PrintsOnUnmount({ level }: { level: 'error' | 'warn' }) {
  useEffect(() => () => console[level]('printed on unmount'), [level])
  return null
}

describe('the console guard', () => {
  // `fails` passes only when the test, its afterEach hooks included, fails. The
  // last case has no following test that could be blamed instead.
  it.fails.each(['error', 'warn'] as const)(
    'fails the test whose unmount prints through console.%s',
    (level) => {
      render(<PrintsOnUnmount level={level} />)
    },
  )
})
