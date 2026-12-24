// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { EventTypeHealthSummary } from './EventTypeHealthSummary'

vi.mock('./useEventTypesHealth', () => ({
  useEventTypesHealth: () =>
    new Map([
      [
        'type-1',
        {
          event_type_id: 'type-1',
          score: 64,
          grade: 'warning',
          scored_events: 189,
          healthy_count: 20,
          warning_count: 160,
          unhealthy_count: 9,
          component_averages: [
            { key: 'contract', value: 0.5, applies_count: 72 },
            { key: 'signals', value: null, applies_count: 0 },
          ],
          worst: [],
        },
      ],
    ]),
}))

describe('EventTypeHealthSummary', () => {
  it('explains the aggregate and links to the docs page', async () => {
    render(
      <MemoryRouter>
        <EventTypeHealthSummary slug="acme" eventTypeId="type-1" onMain />
      </MemoryRouter>,
    )

    fireEvent.focus(screen.getByRole('button', { name: 'About this score' }))
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Each component average covers only the events it applies to.',
    )
    expect(
      screen.getByRole('link', { name: 'How it is scored (opens in a new tab)' }),
    ).toHaveAttribute('href', 'https://docs.tripl.io/use/health-score#event-types-and-the-plan')
  })
})
