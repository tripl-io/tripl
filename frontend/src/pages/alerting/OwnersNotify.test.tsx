import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { OwnersNotify } from './OwnersNotify'

const OWNERS = [
  { user_id: 'u-1', name: 'anna' },
  { user_id: 'u-2', name: 'oleg' },
]

function newClient() {
  return new QueryClient({ defaultOptions: { mutations: { retry: false } } })
}

function wrap(ui: ReactNode, client = newClient()) {
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

describe('OwnersNotify (F07, #260)', () => {
  it('renders nothing for an unowned scope', () => {
    wrap(<OwnersNotify owners={[]} scopeType="event_type" canNotify notify={vi.fn()} target="checkout" />)
    expect(screen.queryByTestId('owners-notify')).toBeNull()
  })

  it('shows the owners to a viewer without the button', () => {
    wrap(<OwnersNotify owners={OWNERS} scopeType="event_type" canNotify={false} notify={vi.fn()} target="checkout" />)
    expect(screen.getByText('Event type owners: @anna, @oleg')).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it("names a metric's owner as the owner, not an event type's", () => {
    wrap(<OwnersNotify owners={[OWNERS[0]!]} scopeType="metric" canNotify={false} notify={vi.fn()} target="Revenue" />)
    expect(screen.getByText('Owner: @anna')).toBeInTheDocument()
  })

  it('emails the owners on click and says who got it', async () => {
    const notify = vi.fn().mockResolvedValue([
      { user_id: 'u-1', name: 'anna', email: 'anna@x.io', status: 'sent' },
      { user_id: 'u-2', name: 'oleg', email: 'oleg@x.io', status: 'skipped', error: 'no email' },
    ])
    wrap(<OwnersNotify owners={OWNERS} scopeType="event_type" canNotify notify={notify} target="checkout" />)

    fireEvent.click(screen.getByRole('button', { name: 'Email owners of checkout now' }))

    expect(await screen.findByText('Emailed anna. Not sent to oleg (no email).')).toBeInTheDocument()
    expect(notify).toHaveBeenCalledTimes(1)
  })

  it('reports a refused request', async () => {
    const notify = vi.fn().mockRejectedValue(new Error('Forbidden'))
    const client = newClient()
    wrap(<OwnersNotify owners={OWNERS} scopeType="event_type" canNotify notify={notify} target="checkout" />, client)

    fireEvent.click(screen.getByRole('button', { name: 'Email owners of checkout now' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not notify owners: Forbidden')
    // Shown here, so no toast repeats it.
    expect(client.getMutationCache().getAll()[0]?.options.meta).toEqual(SILENT_ERROR_META)
  })
})
