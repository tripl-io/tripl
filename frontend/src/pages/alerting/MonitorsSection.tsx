import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bell, Plus, TriangleAlert } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'

import { alertingApi, type AlertRuleUpdatePayload } from '@/api/alerting'
import { anomalySettingsApi } from '@/api/anomalySettings'
import { EmptyState } from '@/components/empty-state'
import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import { Panel } from '@/components/settings/kit'
import { ReadOnlyNotice, StatValueSkeleton } from '@/components/states'
import { Button } from '@/components/ui/button'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import { useConfirm } from '@/hooks/useConfirm'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { formatNumber } from '@/lib/format'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { VIEWER_READ_ONLY_NOTICE } from '@/lib/permissions'
import { countOf } from '@/lib/plural'
import { monitorsSummaryKey, projectAnomalySettingsKey } from '@/lib/queryKeys'
import { useAdaptiveRefetchInterval } from '@/realtime/streamContext'
import type {
  AlertDestination,
  EventType,
  MonitorStatus,
  MonitorSummaryItem,
  ScanConfig,
} from '@/types'

import {
  DETECTION_OFF_MESSAGE,
  defaultRuleForm,
  makeFilterUid,
  messageFormatForDestination,
  ruleFormToPayload,
  ruleToForm,
  withMessageFormat,
  type RuleFormState,
} from './constants'
import {
  NEW_RULE_HIGHLIGHT_MS,
  STATE_FILTER_LABEL,
  ruleGridClass,
  type RuleWithDestination,
} from './monitors-parts/helpers'
import { RuleRow } from './monitors-parts/RuleRow'
import { useRuleMutations } from './monitors-parts/useRuleMutations'
import { RuleEditorDialog } from './RuleEditorDialog'
import { RuleReplayDialog } from './RuleReplayDialog'

export type { RuleWithDestination } from './monitors-parts/helpers'

interface MonitorsSectionProps {
  slug: string
  destinations: AlertDestination[]
  rules: RuleWithDestination[]
  eventTypes: EventType[]
  scans: ScanConfig[]
  /**
   * Whether `scans` has answered. Until it has, a scan-bound rule's scan is
   * UNKNOWN rather than missing, and must not read "unknown scan" — the words
   * for a scan that was deleted. Optional: absent means loaded.
   */
  scansLoaded?: boolean
  /** The scan list failed to load: a bound scan's name is unavailable, not pending. */
  scansFailed?: boolean
  canWrite: boolean
  /**
   * Guided setup's step 3: open the rule form prefilled for the
   * destination the reader has just created. It used to be handed to that
   * destination's card; rules no longer live there, so the section takes it.
   */
  autoOpenRuleForDestinationId: string | null
  /**
   * That destination's name, from the create response: the list may not have
   * refetched it yet when the form opens, and the form is named after it.
   */
  autoOpenRuleDestinationName?: string | null
  onAutoOpenRuleConsumed: () => void
  /** Send the reader to the Destinations section — nothing can route without one. */
  onGoToDestinations: () => void
}

/**
 * "Monitors": every alert rule in the project, with the live state that used to
 * be the standalone Monitors page's only reason to exist.
 *
 * The two surfaces described the same object. `get_monitors_summary` selects
 * AlertRule joined to AlertDestination — the same rows the destination cards
 * rendered — so a rule was read on one nav item and edited on another, which is
 * how the two drifted about its mute state. Merged here:
 * the rule list, its state, and every control that acts on a rule
 * are one screen.
 *
 * State comes from `monitors-summary` and configuration from `destination.rules`,
 * because only the former knows about AlertRuleState. A rule still renders while
 * the summary is in flight — it is not less real for its status being unknown,
 * and blanking the list on every refetch would empty it mid-incident.
 */
export function MonitorsSection({
  slug,
  destinations,
  rules,
  eventTypes,
  scans,
  scansLoaded = true,
  scansFailed = false,
  canWrite,
  autoOpenRuleForDestinationId,
  autoOpenRuleDestinationName = null,
  onAutoOpenRuleConsumed,
  onGoToDestinations,
}: MonitorsSectionProps) {
  const [searchParams, setSearchParams] = useSearchParams()
  const { confirm, dialog } = useConfirm()
  const { notifyStepCompleted } = useDemoScenarioActions()
  const refetchInterval = useAdaptiveRefetchInterval({ activeMs: 60_000 })

  const [ruleDialogOpen, setRuleDialogOpen] = useState(false)
  const [editingRule, setEditingRule] = useState<RuleWithDestination | null>(null)
  const [replayingRule, setReplayingRule] = useState<RuleWithDestination | null>(null)
  // The editor's unsaved edits when the replay was opened from its "Replay
  // with these edits"; null replays the saved rule.
  const [replayDraft, setReplayDraft] = useState<AlertRuleUpdatePayload | null>(null)
  const [ruleForm, setRuleForm] = useState<RuleFormState>(defaultRuleForm())
  const [formDestinationId, setFormDestinationId] = useState('')
  // One rule's settings open at a time. The list is for scanning state; the
  // settings behind this are what the destination card used to print in full on
  // every rule, which is why five rules filled a screen before you could see
  // which of them was firing.
  const [expandedRuleId, setExpandedRuleId] = useState<string | null>(null)
  // The rule just created, lit briefly so the reader can find the row that
  // appeared "somewhere in the table".
  const [highlightRuleId, setHighlightRuleId] = useState<string | null>(null)
  useEffect(() => {
    if (!highlightRuleId) return
    const timer = window.setTimeout(() => setHighlightRuleId(null), NEW_RULE_HIGHLIGHT_MS)
    return () => window.clearTimeout(timer)
  }, [highlightRuleId])
  // Guided setup's hand-off: the header says "Step 3 of 3".
  const [guidedRule, setGuidedRule] = useState(false)

  const summaryQuery = useQuery({
    queryKey: monitorsSummaryKey(slug),
    queryFn: () => alertingApi.getMonitorsSummary(slug),
    enabled: !!slug,
    refetchInterval,
    staleTime: 30_000,
  })
  const summary = summaryQuery.data
  // Project-wide detection, read so a switched-off detector is said above the
  // rules it silences. Same key as Detection settings, so a change
  // there shows here without a reload. Its failure says nothing: the banner is
  // a warning, not a claim this section has to back.
  const detectionQuery = useQuery({
    queryKey: projectAnomalySettingsKey(slug),
    queryFn: () => anomalySettingsApi.get(slug),
    enabled: !!slug,
    meta: SILENT_ERROR_META,
  })
  const detectionOff = detectionQuery.data?.anomaly_detection_enabled === false
  const stateByRule = new Map<string, MonitorSummaryItem>(
    (summary?.monitors ?? []).map(monitor => [monitor.rule_id, monitor]),
  )
  // The stat tiles are toggles over the table below: "Firing 1" is
  // exactly the filter a reader wants, and the strip used to be a row of
  // numbers nothing could be done with. Pressing the lit tile again clears it.
  const [stateFilter, setStateFilter] = useState<MonitorStatus | null>(null)
  const toggleStateFilter = (status: MonitorStatus) =>
    setStateFilter(current => (current === status ? null : status))
  const visibleRules = stateFilter
    ? rules.filter(rule => stateByRule.get(rule.id)?.status === stateFilter)
    : rules

  // Same latch the destination card used, and for the same reason: the prop
  // stays set until the page clears it, so without this it would re-open the
  // form on the render right after the reader closed it. Adjusting state during
  // render is React's documented way to follow a prop.
  const [autoOpenConsumed, setAutoOpenConsumed] = useState(false)
  if (autoOpenRuleForDestinationId && !autoOpenConsumed) {
    setAutoOpenConsumed(true)
    setEditingRule(null)
    // Named after where it sends, so the last step does not open on an empty
    // required field. The reader can rename it.
    const targetName = autoOpenRuleDestinationName
      ?? destinations.find(destination => destination.id === autoOpenRuleForDestinationId)?.name
    setRuleForm({ ...defaultRuleForm(), name: targetName ? `Alerts to ${targetName}` : '' })
    setFormDestinationId(autoOpenRuleForDestinationId)
    setGuidedRule(true)
    setRuleDialogOpen(true)
  }

  /** Close the rule form and hand the guided-setup instruction back as spent. */
  const dismissRuleDialog = () => {
    setRuleDialogOpen(false)
    setEditingRule(null)
    setGuidedRule(false)
    onAutoOpenRuleConsumed()
  }

  const {
    createRuleMut,
    updateRuleMut,
    toggleRuleMut,
    muteMut,
    deletingRules,
    togglingRules,
    mutingRules,
    resetRuleMutations,
    handleDeleteRule,
  } = useRuleMutations({
    slug,
    formDestinationId,
    ruleForm,
    editingRule,
    dismissRuleDialog,
    setRuleForm,
    setHighlightRuleId,
    notifyStepCompleted,
    confirm,
  })

  const closeRuleDialog = () => {
    dismissRuleDialog()
    resetRuleMutations()
  }

  // Picking another destination keeps the message format only when that
  // channel supports it. `slack_mrkdwn` carried over to a Telegram destination
  // was a 422 on Create, over a format Select that rendered blank.
  const changeFormDestination = (destinationId: string) => {
    setFormDestinationId(destinationId)
    const type = destinations.find(destination => destination.id === destinationId)?.type
    if (!type) return
    setRuleForm(current => {
      const messageFormat = messageFormatForDestination(current.message_format, type)
      return messageFormat === current.message_format
        ? current
        : withMessageFormat(current, messageFormat)
    })
  }

  const openNewRule = () => {
    resetRuleMutations()
    openBlankRuleForm(null)
  }

  // `metricId` scopes the new rule to one catalog metric: metrics on, the
  // other scopes off, and a metric filter naming it (#246).
  function openBlankRuleForm(metricId: string | null) {
    setEditingRule(null)
    setRuleForm(
      metricId
        ? {
            ...defaultRuleForm(),
            include_project_total: false,
            include_event_types: false,
            include_events: false,
            include_metrics: true,
            filters: [{ uid: makeFilterUid(), field: 'metric', operator: 'in', values: [metricId] }],
          }
        : defaultRuleForm(),
    )
    // Prefill only when there is no choice to make: exactly one ENABLED
    // destination — a disabled one next to it is not a real choice.
    // With several, the picker starts empty and Create names it on submit,
    // rather than silently routing to whichever sorted first.
    const enabled = destinations.filter(destination => destination.enabled)
    setFormDestinationId(
      enabled.length === 1
        ? (enabled[0]?.id ?? '')
        : destinations.length === 1 ? (destinations[0]?.id ?? '') : '',
    )
    setRuleDialogOpen(true)
  }

  // `?new=rule` opens the create form on arrival — the inbox's "Create a rule"
  // and a metric page's "Create alert…" (`&metric=<id>`) link
  // here. Latched during render like the guided-setup hand-off above, then the
  // params are dropped so Back or a refresh does not reopen it.
  const newRuleRequested = searchParams.get('new') === 'rule'
  const newRuleMetricId = searchParams.get('metric')
  const [newRuleConsumed, setNewRuleConsumed] = useState(false)
  if (newRuleRequested && canWrite && !newRuleConsumed) {
    setNewRuleConsumed(true)
    openBlankRuleForm(newRuleMetricId)
  } else if (!newRuleRequested && newRuleConsumed) {
    // Spent and stripped: the next `?new=rule` opens the form again.
    setNewRuleConsumed(false)
  }
  useEffect(() => {
    if (!newRuleRequested) return
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        params.delete('new')
        params.delete('metric')
        return params
      },
      { replace: true },
    )
  }, [newRuleRequested, setSearchParams])

  const openEditRule = (rule: RuleWithDestination) => {
    resetRuleMutations()
    setEditingRule(rule)
    setRuleForm(ruleToForm(rule))
    setFormDestinationId(rule.destination_id)
    setRuleDialogOpen(true)
  }

  // `?edit=<rule id>` opens that rule's editor on arrival — the rule detail
  // page's "Edit rule" links here. Latched once the rule is in the list, then
  // the param is dropped so Back or a refresh does not reopen it.
  const editRuleRequested = searchParams.get('edit')
  const [editRuleConsumed, setEditRuleConsumed] = useState<string | null>(null)
  if (editRuleRequested && canWrite && editRuleConsumed !== editRuleRequested) {
    const requested = rules.find(rule => rule.id === editRuleRequested)
    if (requested) {
      setEditRuleConsumed(editRuleRequested)
      openEditRule(requested)
    }
  }
  useEffect(() => {
    if (!editRuleRequested || editRuleConsumed !== editRuleRequested) return
    setSearchParams(
      current => {
        const params = new URLSearchParams(current)
        params.delete('edit')
        return params
      },
      { replace: true },
    )
  }, [editRuleRequested, editRuleConsumed, setSearchParams])

  const ruleMutation = editingRule ? updateRuleMut : createRuleMut
  const hasDestinations = destinations.length > 0
  // Through the shared count helper, like the sibling audit panel. This was
  // `${rules.length} routing` — a count with its noun missing, which reads as an
  // unfinished template sitting directly on top of a table of numbers.
  // "Alert rule", the one name for this object: the tab, the button,
  // the dialog and this count used to say Monitors, rule, alert rule and
  // routing rule.
  const rulesSubtitle = rules.length === 0
    ? undefined
    : stateFilter
      ? `${visibleRules.length} of ${countOf(rules.length, 'alert rule', 'alert rules')} · ${STATE_FILTER_LABEL[stateFilter].toLowerCase()}`
      : countOf(rules.length, 'alert rule', 'alert rules')
  const destinationById = new Map(destinations.map(destination => [destination.id, destination]))

  return (
    <>
      {dialog}

      {/* Once, above everything this section can no longer offer to change —
          rather than a tooltip on each of the switches and bins that are simply
          absent below. */}
      {!canWrite && <ReadOnlyNotice>{VIEWER_READ_ONLY_NOTICE}</ReadOnlyNotice>}
      {detectionOff && (
        <p
          role="status"
          className="m-0 flex flex-wrap items-start gap-2 rounded-card border px-3 py-2.5 text-body-sm border-warning bg-warning-soft"
        >
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-warning" />
          <span className="min-w-0 flex-1">{DETECTION_OFF_MESSAGE}</span>
          <Link to={projectPath(currentOrgSlug(), slug, '/settings/monitoring')} className="underline underline-offset-2">
            Detection settings
          </Link>
        </p>
      )}

      {/* Hidden entirely when nothing is configured, so an all-zero
          FIRING/WARNING/HEALTHY row never sits above the empty state. */}
      {rules.length > 0 && (
        <MiniStatStrip boxed>
          {/* A skeleton, not "—" or a green "Healthy", until the summary
              answers: a count the query has not returned is not a count,
              and a green tone on it is a false all-clear. */}
          {/* Each state tile is a toggle once the summary has answered: a
              filter over counts nobody has seen yet would hide rows on a
              guess. */}
          <MiniStat
            label="Firing"
            value={summary ? formatNumber(summary.firing_count) : <StatValueSkeleton />}
            tone={summary && summary.firing_count > 0 ? 'danger' : 'neutral'}
            pulse={!!summary && summary.firing_count > 0}
            delta={summary && summary.firing_count > 0 ? 'now' : undefined}
            onPress={summary ? () => toggleStateFilter('firing') : undefined}
            pressed={stateFilter === 'firing'}
            title="Show only firing rules"
          />
          <MiniStat
            label="Warning"
            value={summary ? formatNumber(summary.warning_count) : <StatValueSkeleton />}
            tone={summary && summary.warning_count > 0 ? 'warning' : 'neutral'}
            onPress={summary ? () => toggleStateFilter('warning') : undefined}
            pressed={stateFilter === 'warning'}
            title="Show only rules in warning"
          />
          {/* Neutral: a green figure beside two grey zeros made the one
              count that needs nothing the loudest tile on the strip.
              Colour is for Firing and Warning, and only when non-zero. */}
          <MiniStat
            label="Healthy"
            value={summary ? formatNumber(summary.healthy_count) : <StatValueSkeleton />}
            onPress={summary ? () => toggleStateFilter('healthy') : undefined}
            pressed={stateFilter === 'healthy'}
            title="Show only healthy rules"
          />
          <MiniStat label="Rules" value={formatNumber(rules.length)} />
        </MiniStatStrip>
      )}

      <Panel
        title="Rules"
        subtitle={rulesSubtitle}
        right={
          canWrite && hasDestinations && rules.length > 0 ? (
            // Exactly one coach mark, and only where a demo can act on it: the
            // local sink is the destination whose deliveries never leave the
            // instance. It followed the rule form out of the destination card.
            <ScenarioCoachMark
              step="alerting/create-rule"
              when={destinations.some(destination => destination.is_local)}
            >
              {/* Marked for the `c` shortcut, which otherwise looks for "New …". */}
              <Button size="sm" variant="outline" onClick={openNewRule} data-create-action="">
                <Plus className="mr-2 h-4 w-4" />
                New rule
              </Button>
            </ScenarioCoachMark>
          ) : undefined
        }
      >
        {rules.length === 0 ? (
          <div className="py-6">
            <EmptyState
              icon={Bell}
              title="No rules yet"
              description={
                hasDestinations
                  ? 'tripl already watches every event’s rhythm and raises signals on spikes and drops. A rule decides which of those signals matter and where they go.'
                  : 'A rule delivers to a destination, and this project has none yet. Add a destination first, then route signals to it.'
              }
              action={
                !canWrite
                  ? undefined
                  : hasDestinations
                    ? (
                        <Button size="sm" onClick={openNewRule}>
                          <Plus className="mr-2 h-4 w-4" />
                          New rule
                        </Button>
                      )
                    : (
                        <Button size="sm" variant="outline" onClick={onGoToDestinations}>
                          Go to Destinations
                        </Button>
                      )
              }
            />
          </div>
        ) : (
          <div>
            <div role="table" aria-label="Alert rules">
              {/* The header is a table's; below `md` each row is a card that
                  carries its own labels, so there is nothing to head. */}
              <div role="rowgroup" className="hidden md:block">
                <div
                  role="row"
                  className={`${ruleGridClass(canWrite)} border-b py-2 micro-label border-border-subtle text-fg-tertiary`}
                >
                  <span role="columnheader">Rule</span>
                  <span role="columnheader">Condition</span>
                  <span role="columnheader" className="hidden lg:block">Routes to</span>
                  <span role="columnheader">State</span>
                  <span role="columnheader">Last fired</span>
                  <span role="columnheader" className="text-right">Actions</span>
                </div>
              </div>
              <div role="rowgroup">
                {stateFilter && visibleRules.length === 0 && (
                  <div role="row">
                    <p role="cell" className="flex flex-wrap items-center gap-2 py-4 text-body-sm text-fg-tertiary">
                      No rules are {STATE_FILTER_LABEL[stateFilter].toLowerCase()} right now.
                      <Button type="button" variant="link" size="sm" className="h-auto p-0" onClick={() => setStateFilter(null)}>
                        Show all rules
                      </Button>
                    </p>
                  </div>
                )}
                {visibleRules.map(rule => (
                  <RuleRow
                    key={rule.id}
                    slug={slug}
                    rule={rule}
                    destination={destinationById.get(rule.destination_id)}
                    highlighted={highlightRuleId === rule.id}
                    state={stateByRule.get(rule.id)}
                    scans={scans}
                    scansLoaded={scansLoaded}
                    scansFailed={scansFailed}
                    expanded={expandedRuleId === rule.id}
                    onToggleExpanded={() =>
                      setExpandedRuleId(current => (current === rule.id ? null : rule.id))
                    }
                    canWrite={canWrite}
                    isTogglePending={togglingRules.pending.has(rule.id)}
                    isMutePending={mutingRules.pending.has(rule.id)}
                    isDeletePending={deletingRules.pending.has(rule.id)}
                    onToggle={enabled => toggleRuleMut.mutate({ rule, enabled })}
                    onMute={mutedUntil => muteMut.mutate({ rule, mutedUntil })}
                    onReplay={() => { setReplayDraft(null); setReplayingRule(rule) }}
                    onEdit={() => openEditRule(rule)}
                    onDelete={() => void handleDeleteRule(rule)}
                  />
                ))}
              </div>
            </div>
          </div>
        )}
      </Panel>

      {/* Gated on the role as well as on the open flag: `refresh()` can rewrite
          the session mid-visit, and an editor form left open across a demotion
          would still submit its Save. */}
      <RuleEditorDialog
        open={canWrite && ruleDialogOpen}
        onClose={closeRuleDialog}
        slug={slug}
        destinations={destinations}
        destinationId={formDestinationId}
        onDestinationIdChange={changeFormDestination}
        isEditing={!!editingRule}
        ruleForm={ruleForm}
        setRuleForm={setRuleForm}
        eventTypes={eventTypes}
        scans={scans}
        scansLoaded={scansLoaded}
        scansFailed={scansFailed}
        // Both replays from inside the editor: the rule on file, and
        // the rule with this form's edits laid over it server-side, unsaved.
        onReplaySaved={editingRule ? () => { setReplayDraft(null); setReplayingRule(editingRule) } : undefined}
        onReplayDraft={
          editingRule
            ? () => { setReplayDraft(ruleFormToPayload(ruleForm)); setReplayingRule(editingRule) }
            : undefined
        }
        // Rides the monitors-summary response this section already polls, so the
        // editor gains the fact without a second request. Undefined until that
        // request answers, which the dialog reads as "say nothing yet".
        scopeReadiness={summary?.scope_readiness}
        guidedStep={guidedRule && !editingRule}
        onSubmit={() => ruleMutation.mutate()}
        isPending={ruleMutation.isPending}
        isError={ruleMutation.isError}
        error={ruleMutation.error}
      />

      {replayingRule && (
        <RuleReplayDialog
          open={!!replayingRule}
          onOpenChange={value => { if (!value) { setReplayingRule(null); setReplayDraft(null) } }}
          slug={slug}
          destinationId={replayingRule.destination_id}
          rule={replayingRule}
          scans={scans}
          draft={replayDraft}
        />
      )}
    </>
  )
}
