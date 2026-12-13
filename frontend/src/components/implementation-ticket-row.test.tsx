import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ImplementationTicket } from '@/types/tracker'
import { ImplementationTicketRow } from './implementation-ticket-row'

function ticket(overrides: Partial<ImplementationTicket>): ImplementationTicket {
  return {
    id: 't1',
    project_id: 'project-1',
    branch_id: 'branch-1',
    tracker_type: 'jira',
    external_id: '1',
    external_key: 'WIND-1',
    external_url: 'https://tracker.example.com/browse/WIND-1',
    status: 'open',
    summary: 'Track signup',
    event_ids: [],
    closed_at: null,
    created_at: '2026-06-25T10:00:00Z',
    updated_at: '2026-06-25T10:00:00Z',
    ...overrides,
  }
}

describe('ImplementationTicketRow', () => {
  it('links an https ticket URL', () => {
    render(<ImplementationTicketRow ticket={ticket({})} />)
    const link = screen.getByRole('link', { name: /WIND-1/ })
    expect(link.getAttribute('href')).toBe('https://tracker.example.com/browse/WIND-1')
  })

  it('renders plain text for a javascript: URL', () => {
    render(
      <ImplementationTicketRow
        ticket={ticket({ external_url: 'javascript:alert(1)' })}
      />,
    )
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('WIND-1')).toBeTruthy()
  })
})
