import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { alertingApi } from '@/api/alerting'
import type { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import type { useConfirm } from '@/hooks/useConfirm'
import { SILENT_ERROR_META, surfaceError } from '@/lib/errorFeedback'

import { invalidateAlertingConfig } from '../alertingCache'
import {
  defaultRuleForm,
  ruleFormToPayload,
  ruleFormToUpdatePayload,
  type RuleFormState,
} from '../constants'
import { describeDeletionImpact } from '../deletionImpact'
import { usePendingIds } from '../usePendingIds'

import type { RuleWithDestination } from './helpers'

export function useRuleMutations({
  slug,
  formDestinationId,
  ruleForm,
  editingRule,
  dismissRuleDialog,
  setRuleForm,
  setHighlightRuleId,
  notifyStepCompleted,
  confirm,
}: {
  slug: string
  formDestinationId: string
  ruleForm: RuleFormState
  editingRule: RuleWithDestination | null
  dismissRuleDialog: () => void
  setRuleForm: (next: RuleFormState) => void
  setHighlightRuleId: (id: string | null) => void
  notifyStepCompleted: ReturnType<typeof useDemoScenarioActions>['notifyStepCompleted']
  confirm: ReturnType<typeof useConfirm>['confirm']
}) {
  const qc = useQueryClient()

  // Every write goes through the one shared invalidation: a rule write also
  // moves the Inbox, the delivery log and this section's own summary.
  // Create and update render their error inside the dialog,
  // so they keep the global toast out of it.
  const createRuleMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => alertingApi.createRule(slug, formDestinationId, ruleFormToPayload(ruleForm)),
    onSuccess: created => {
      invalidateAlertingConfig(qc, slug)
      // Said, like a created destination is; the two halves of this
      // page used to behave differently.
      toast.success(`Rule "${created.name}" created`)
      setHighlightRuleId(created.id)
      dismissRuleDialog()
      setRuleForm(defaultRuleForm())
      // A created rule lands the alerting chapter's step — inert outside the
      // demo scenario (the reducer drops every other step).
      notifyStepCompleted('alerting/create-rule')
    },
  })

  const updateRuleMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => {
      if (!editingRule) throw new Error('Missing rule')
      return alertingApi.updateRule(
        slug,
        editingRule.destination_id,
        editingRule.id,
        ruleFormToUpdatePayload(ruleForm),
      )
    },
    onSuccess: saved => {
      invalidateAlertingConfig(qc, slug)
      toast.success(`Rule "${saved.name}" saved`)
      dismissRuleDialog()
      setRuleForm(defaultRuleForm())
    },
  })

  // The row-level writes below have no dialog to report in, and each used to
  // fail with nothing on screen: the switch snapped back, the bin did nothing.
  // They say why in a toast that keeps the global backstop's 401
  // silence, request reference and dedupe (`surfaceError`).
  const reportRowWriteError = (error: unknown) => surfaceError(error)

  const deletingRules = usePendingIds()
  const togglingRules = usePendingIds()
  const mutingRules = usePendingIds()

  const deleteRuleMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (rule: RuleWithDestination) =>
      alertingApi.deleteRule(slug, rule.destination_id, rule.id),
    onMutate: rule => deletingRules.start(rule.id),
    onSettled: (_data, _error, rule) => deletingRules.finish(rule.id),
    onSuccess: (_, rule) => {
      invalidateAlertingConfig(qc, slug)
      toast.success(`Rule "${rule.name}" deleted`)
    },
    onError: reportRowWriteError,
  })

  // `checked` is the server's value, never local state, so a rejected write
  // cannot leave the switch showing a position the server refused. Pending is
  // scoped to the ONE rule being written: a shared flag disables the neighbours
  // for the duration of somebody else's request.
  const toggleRuleMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: ({ rule, enabled }: { rule: RuleWithDestination; enabled: boolean }) =>
      alertingApi.updateRule(slug, rule.destination_id, rule.id, { enabled }),
    onMutate: ({ rule }) => togglingRules.start(rule.id),
    onSettled: (_data, _error, { rule }) => togglingRules.finish(rule.id),
    onSuccess: () => invalidateAlertingConfig(qc, slug),
    onError: reportRowWriteError,
  })

  // Mute moved off the standalone monitor page onto the row. It writes the same
  // `muted_until` the destination card reads, so the two cannot disagree — they
  // are now the same screen.
  const muteMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: ({ rule, mutedUntil }: { rule: RuleWithDestination; mutedUntil: string | null }) =>
      mutedUntil === null
        ? alertingApi.unmuteMonitor(slug, rule.id)
        : alertingApi.muteMonitor(slug, rule.id, mutedUntil),
    onMutate: ({ rule }) => mutingRules.start(rule.id),
    onSettled: (_data, _error, { rule }) => mutingRules.finish(rule.id),
    onSuccess: () => invalidateAlertingConfig(qc, slug),
    onError: reportRowWriteError,
  })

  // The dialog's error is the previous attempt's; a fresh opening must not
  // show it. Reset on every close and every open, since the
  // guided-setup auto-open above cannot reset during render.
  const resetRuleMutations = () => {
    createRuleMut.reset()
    updateRuleMut.reset()
  }

  const handleDeleteRule = async (rule: RuleWithDestination) => {
    const ok = await confirm({
      title: 'Delete alert rule',
      message: `Delete "${rule.name}"? ${describeDeletionImpact(rule.total_deliveries, rule.incident_count)}`,
      confirmLabel: 'Delete',
      variant: 'danger',
    })
    // Never a second DELETE for the same rule; another rule's delete in flight
    // does not hold this one back.
    if (ok && !deletingRules.isInFlight(rule.id)) deleteRuleMut.mutate(rule)
  }

  return {
    createRuleMut,
    updateRuleMut,
    toggleRuleMut,
    muteMut,
    deletingRules,
    togglingRules,
    mutingRules,
    resetRuleMutations,
    handleDeleteRule,
  }
}
