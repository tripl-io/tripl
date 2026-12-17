import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { alertingApi } from '@/api/alerting'
import type { AlertDestination, AlertRule } from '@/types'

import { QuickAlertsCard } from './QuickAlertsCard'

function renderCard(canWrite = true) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <QuickAlertsCard slug="demo" canWrite={canWrite} />
    </QueryClientProvider>,
  )
}

const created = { id: 'dest-9', name: 'Slack digest' } as AlertDestination

afterEach(() => {
  vi.restoreAllMocks()
})

describe('QuickAlertsCard', () => {
  it('creates a digest destination and a volume-and-release alert rule in one step', async () => {
    const createDestination = vi.spyOn(alertingApi, 'createDestination').mockResolvedValue(created)
    const createRule = vi.spyOn(alertingApi, 'createRule').mockResolvedValue({ id: 'rule-1' } as AlertRule)
    renderCard()

    expect(screen.getByRole('heading', { name: 'Where should alerts go?' })).toBeInTheDocument()
    const submit = screen.getByRole('button', { name: 'Create daily digest' })
    expect(submit).toBeDisabled()

    fireEvent.change(screen.getByLabelText('Slack webhook URL'), {
      target: { value: ' https://hooks.slack.com/services/T/B/x ' },
    })
    fireEvent.click(submit)

    await waitFor(() => expect(createRule).toHaveBeenCalledTimes(1))
    expect(createDestination).toHaveBeenCalledWith('demo', expect.objectContaining({
      type: 'slack',
      name: 'Slack digest',
      delivery_schedule_cron: '0 9 * * *',
      webhook_url: 'https://hooks.slack.com/services/T/B/x',
    }))
    const [, destinationId, rule] = createRule.mock.calls[0] ?? []
    expect(destinationId).toBe('dest-9')
    expect(rule).toMatchObject({
      include_project_total: true,
      include_event_types: true,
      include_events: true,
      include_release_regressions: true,
      include_schema_drifts: false,
      include_distribution_drifts: false,
      include_variable_value_drifts: false,
      include_metrics: false,
      include_source_freshness: false,
      include_lifecycle: false,
      include_property_drifts: false,
    })
  })

  it('sends the Telegram fields when Telegram is picked', async () => {
    const createDestination = vi.spyOn(alertingApi, 'createDestination').mockResolvedValue(created)
    vi.spyOn(alertingApi, 'createRule').mockResolvedValue({ id: 'rule-1' } as AlertRule)
    renderCard()

    fireEvent.click(screen.getByRole('radio', { name: 'Telegram' }))
    fireEvent.change(screen.getByLabelText('Bot token'), { target: { value: '123:abc' } })
    fireEvent.change(screen.getByLabelText('Chat ID'), { target: { value: '-100200' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create daily digest' }))

    await waitFor(() => expect(createDestination).toHaveBeenCalled())
    expect(createDestination.mock.calls[0]?.[1]).toMatchObject({
      type: 'telegram',
      name: 'Telegram digest',
      delivery_schedule_cron: '0 9 * * *',
      bot_token: '123:abc',
      chat_id: '-100200',
    })
  })

  it('retries only the alert rule when the destination was already created', async () => {
    const createDestination = vi.spyOn(alertingApi, 'createDestination').mockResolvedValue(created)
    const createRule = vi
      .spyOn(alertingApi, 'createRule')
      .mockRejectedValueOnce(new Error('Rule refused'))
      .mockResolvedValueOnce({ id: 'rule-1' } as AlertRule)
    renderCard()

    fireEvent.change(screen.getByLabelText('Slack webhook URL'), { target: { value: 'https://hooks.slack.com/x' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create daily digest' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The destination "Slack digest" was created, but its alert rule was not: Rule refused',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Add the alert rule' }))
    await waitFor(() => expect(createRule).toHaveBeenCalledTimes(2))
    expect(createDestination).toHaveBeenCalledTimes(1)
  })

  it('gives a member without write access copyable instructions instead of the form', () => {
    renderCard(false)

    expect(screen.queryByRole('button', { name: 'Create daily digest' })).not.toBeInTheDocument()
    // The guided setup's viewer notice explains the role; the card does not repeat it.
    expect(screen.queryByText(/needs the editor or owner role/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Send instructions to the owner' }))
    expect((screen.getByRole('textbox', { name: 'Instructions for the owner' }) as HTMLTextAreaElement).value).toContain(
      'Where should alerts go?',
    )
  })
})
