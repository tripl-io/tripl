import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { NotificationPrefsCard } from './NotificationPrefsCard'

const { getPrefs, updatePrefs } = vi.hoisted(() => ({
  getPrefs: vi.fn(),
  updatePrefs: vi.fn(),
}))

vi.mock('@/api/notifications', () => ({
  notificationsApi: { getPrefs, updatePrefs },
}))

beforeEach(() => {
  getPrefs.mockReset()
  updatePrefs.mockReset()
})

describe('NotificationPrefsCard', () => {
  it('describes owner alerts and asks in the card copy and mentions toggle', async () => {
    getPrefs.mockResolvedValue({
      email_mode: 'daily',
      mentions_email: true,
      email_available: true,
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <NotificationPrefsCard />
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText(/alerts on what you own/i),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Email me when I am mentioned or asked to look at something'),
    ).toBeInTheDocument()
  })
})
