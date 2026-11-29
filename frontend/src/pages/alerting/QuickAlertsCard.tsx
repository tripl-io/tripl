import { useState, type FormEvent } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { alertingApi } from '@/api/alerting'
import { OwnerInstructionsButton } from '@/components/OwnerInstructionsButton'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { PasswordInput } from '@/components/ui/password-input'
import { getErrorMessage } from '@/lib/utils'
import type { AlertDestination } from '@/types'

import { invalidateAlertingConfig } from './alertingCache'
import {
  EMPTY_QUICK_DRAFT,
  quickAlertsOwnerInstructions,
  quickDestinationPayload,
  quickDraftComplete,
  quickRulePayload,
  type QuickAlertsDraft,
} from './quickAlerts'

const CHANNEL_OPTIONS = [
  { value: 'slack', label: 'Slack' },
  { value: 'telegram', label: 'Telegram' },
  { value: 'email', label: 'Email' },
] as const

/**
 * "Where should alerts go?" — one step that creates a destination and an alert
 * rule on it: volume changes and release regressions, delivered as a daily
 * digest. Everything else stays opt-in on the rule, editable afterwards.
 */
export function QuickAlertsCard({ slug, canWrite }: { slug: string; canWrite: boolean }) {
  const qc = useQueryClient()
  const [draft, setDraft] = useState<QuickAlertsDraft>(EMPTY_QUICK_DRAFT)
  const [error, setError] = useState<string | null>(null)
  // A destination made by an earlier attempt whose rule then failed: the retry
  // adds the rule to it rather than creating a second destination.
  const [orphan, setOrphan] = useState<AlertDestination | null>(null)

  const create = useMutation({
    mutationFn: async () => {
      const destination = orphan ?? (await alertingApi.createDestination(slug, quickDestinationPayload(draft)))
      try {
        await alertingApi.createRule(slug, destination.id, quickRulePayload())
      } catch (ruleError) {
        setOrphan(destination)
        throw ruleError
      }
      return destination
    },
    onSuccess: destination => {
      setError(null)
      setOrphan(null)
      toast.success(`Alerts go to "${destination.name}": a daily digest of volume and release changes`)
      invalidateAlertingConfig(qc, slug)
    },
    onError: err => {
      setError(getErrorMessage(err, 'Could not create the alerts.'))
    },
  })

  const set = (patch: Partial<QuickAlertsDraft>) => setDraft(current => ({ ...current, ...patch }))
  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    if ((!orphan && !quickDraftComplete(draft)) || create.isPending) return
    create.mutate()
  }

  return (
    <section
      aria-labelledby="quick-alerts-title"
      className="grid gap-3 rounded-card border border-border bg-surface p-4"
    >
      <div className="grid gap-1">
        <h2 id="quick-alerts-title" className="m-0 text-body font-semibold">Where should alerts go?</h2>
        <p className="m-0 max-w-prose text-body-sm text-fg-secondary">
          One step: tripl creates a destination and an alert rule on it. You get a digest every morning at 09:00
          (project time) with volume changes and release regressions. Other findings stay off until you turn them on
          in the rule.
        </p>
      </div>

      {canWrite ? (
        <form className="grid gap-3" onSubmit={onSubmit} aria-labelledby="quick-alerts-title">
          {/* Radios, not toggle buttons: the checklist below already has a
              button per channel, and one name should mean one control. */}
          <fieldset className="m-0 flex flex-wrap gap-2 border-0 p-0" disabled={orphan !== null}>
            <legend className="sr-only">Channel</legend>
            {CHANNEL_OPTIONS.map(option => (
              <label
                key={option.value}
                className="flex cursor-pointer items-center gap-2 rounded-control border border-border px-3 py-1.5 text-body-sm has-[:checked]:border-(--accent) has-[:checked]:bg-surface-hover"
              >
                <input
                  type="radio"
                  name="quick-alerts-channel"
                  value={option.value}
                  checked={draft.channel === option.value}
                  onChange={() => set({ channel: option.value })}
                />
                {option.label}
              </label>
            ))}
          </fieldset>
          {draft.channel === 'slack' && (
            <div className="grid gap-1.5">
              <Label htmlFor="quick-alerts-webhook">Slack webhook URL</Label>
              <PasswordInput
                id="quick-alerts-webhook"
                value={draft.webhookUrl}
                onChange={e => set({ webhookUrl: e.target.value })}
                placeholder="https://hooks.slack.com/services/…"
                disabled={orphan !== null}
              />
            </div>
          )}
          {draft.channel === 'telegram' && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="quick-alerts-bot-token">Bot token</Label>
                <PasswordInput
                  id="quick-alerts-bot-token"
                  value={draft.botToken}
                  onChange={e => set({ botToken: e.target.value })}
                  placeholder="123456:ABC…"
                  disabled={orphan !== null}
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="quick-alerts-chat-id">Chat ID</Label>
                <Input
                  id="quick-alerts-chat-id"
                  value={draft.chatId}
                  onChange={e => set({ chatId: e.target.value })}
                  disabled={orphan !== null}
                />
              </div>
            </div>
          )}
          {draft.channel === 'email' && (
            <div className="grid gap-1.5">
              <Label htmlFor="quick-alerts-recipients">Recipients</Label>
              <Input
                id="quick-alerts-recipients"
                value={draft.emailRecipients}
                onChange={e => set({ emailRecipients: e.target.value })}
                placeholder="analytics@example.com, team@example.com"
                disabled={orphan !== null}
              />
            </div>
          )}
          {error && (
            <p role="alert" className="m-0 text-body-sm text-danger">
              {orphan
                ? `The destination "${orphan.name}" was created, but its alert rule was not: ${error}`
                : error}
            </p>
          )}
          <div>
            <Button type="submit" size="sm" disabled={(!orphan && !quickDraftComplete(draft)) || create.isPending}>
              {create.isPending ? 'Creating…' : orphan ? 'Add the alert rule' : 'Create alerts'}
            </Button>
          </div>
        </form>
      ) : (
        <div className="grid gap-2">
          <p className="m-0 text-body-sm text-fg-secondary">
            Creating a destination needs the editor or owner role.
          </p>
          <div>
            <OwnerInstructionsButton
              instructions={quickAlertsOwnerInstructions(`${window.location.origin}${window.location.pathname}`)}
            />
          </div>
        </div>
      )}
    </section>
  )
}
