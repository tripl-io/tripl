import { useEffect, useRef } from 'react'
import { BellOff, ChevronDown, ChevronRight, History, Pencil } from 'lucide-react'
import { Link } from 'react-router-dom'

import { Chip } from '@/components/primitives/chip'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/ui/icon-button'
import { scrollBehavior } from '@/components/ui/scroll-behavior'
import { Switch } from '@/components/ui/switch'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { formatDateTime, formatRelativeTime } from '@/lib/datetime'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'
import {
  MONITOR_STATUS_LABEL as STATUS_LABEL,
  MONITOR_STATUS_TONE as STATUS_TONE,
} from '@/lib/statusLexicon'
import type { AlertDestination, MonitorSummaryItem, ScanConfig } from '@/types'

import { ChannelGlyph, channelLabel } from '../channelMeta'
import {
  directionSummary,
  formatCooldown,
  isDefaultMessageTemplate,
  ruleConditionSummary,
  scopeSummary,
} from '../constants'
import { describeDeletionImpact } from '../deletionImpact'
import { describeCron } from '../deliverySchedule'
import { ruleDeliveryHealthLabel } from '../ruleDeliveryLabel'

import { ruleGridClass, scanSettingLabel, type RuleWithDestination } from './helpers'
import { RuleActionsMenu } from './RuleActionsMenu'

interface RuleRowProps {
  slug: string
  rule: RuleWithDestination
  /** The destination the rule hangs off; its type names the channel. */
  destination: AlertDestination | undefined
  /** Just created: lit briefly and scrolled into view. */
  highlighted: boolean
  state: MonitorSummaryItem | undefined
  scans: ScanConfig[]
  scansLoaded: boolean
  scansFailed: boolean
  expanded: boolean
  onToggleExpanded: () => void
  canWrite: boolean
  isTogglePending: boolean
  isMutePending: boolean
  isDeletePending: boolean
  onToggle: (enabled: boolean) => void
  onMute: (mutedUntil: string | null) => void
  onReplay: () => void
  onEdit: () => void
  onDelete: () => void
}

export function RuleRow({
  slug,
  rule,
  destination,
  highlighted,
  state,
  scans,
  scansLoaded,
  scansFailed,
  expanded,
  onToggleExpanded,
  canWrite,
  isTogglePending,
  isMutePending,
  isDeletePending,
  onToggle,
  onMute,
  onReplay,
  onEdit,
  onDelete,
}: RuleRowProps) {
  const tone = state ? STATUS_TONE[state.status] : 'neutral'
  const settingsId = `rule-settings-${rule.id}`
  // Built from the rule itself, not from the summary: the condition is
  // configuration, so it renders correctly while the state request is still in
  // flight. Sans and in words, with what it watches underneath, so a
  // metrics-only rule no longer reads like every other rule. The
  // shared cooldown formatter keeps one rule one duration on every screen.
  const { condition, watches } = ruleConditionSummary(rule, {
    schedule: destination?.delivery_schedule_cron ? describeCron(destination.delivery_schedule_cron) : null,
  })
  const destinationType = destination?.type ?? state?.destination_type
  const channel = destinationType ? channelLabel(destinationType) : null

  const rowRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // `?.`: jsdom has no scrollIntoView, and a highlight is not worth a throw.
    if (highlighted) rowRef.current?.scrollIntoView?.({ block: 'nearest', behavior: scrollBehavior() })
  }, [highlighted])

  return (
    <>
      <div
        ref={rowRef}
        role="row"
        className={`${ruleGridClass(canWrite)} flex min-h-(--row-h) flex-wrap items-center gap-x-3 gap-y-2 border-b py-3 transition-colors duration-700 last:border-0 md:py-2.5 ${highlighted ? 'bg-accent-soft' : ''} border-border-subtle`}
        data-highlighted={highlighted || undefined}
      >
        {/* Nothing in this table ellipsizes but the destination name. Every text
            cell carried `truncate`, and at the width this panel actually gets, a
            two-row table cut five separate strings at once — including
            CONDITION, which is the whole payload of the row. Wrapping costs a
            row a line; an ellipsis costs the fact. */}
        <span role="cell" className="flex min-w-0 basis-full flex-col gap-1 md:basis-auto">
          {/* One line: the chevron, the dot and the name never wrap apart, so
              the dot cannot sit alone on a line above its rule. */}
          <span className="flex min-w-0 flex-nowrap items-center gap-1.5">
            {/* Expands the settings this list does not have room for. `Settings`
                names what opens, not the widget — a bare chevron says nothing
                about what is behind it. */}
            <button
              type="button"
              onClick={onToggleExpanded}
              aria-expanded={expanded}
              // Only while the row it names is in the document: an
              // aria-controls pointing at nothing is a broken reference.
              aria-controls={expanded ? settingsId : undefined}
              aria-label={`${expanded ? 'Hide' : 'Show'} settings for ${rule.name}`}
              className="shrink-0 rounded-sm p-0.5 transition-colors hover:bg-[var(--surface-hover)] text-fg-tertiary"
            >
              {expanded
                ? <ChevronDown aria-hidden="true" className="h-3.5 w-3.5" />
                : <ChevronRight aria-hidden="true" className="h-3.5 w-3.5" />}
            </button>
            {/* No status dot: the State cell's pill already says Firing, Warning
                or Healthy, and a dot beside the name said it a second time. */}
            {/* The detail page is the rule's fired history — the one thing
                neither this row nor its expansion can carry. */}
            <Link
              to={projectPath(currentOrgSlug(), slug, `/monitors/${rule.id}`)}
              className="min-w-0 break-words text-body-sm font-medium no-underline hover:underline text-fg"
            >
              {rule.name}
            </Link>
            {!rule.enabled && <Chip tone="neutral" size="xs" className="shrink-0">off</Chip>}
          </span>
          {/* A rule's mute is a STATE, shown as one — BellOff on every unmuted
              row read as "muted". The only mute ACTION is in the menu.

              The MIRROR IMAGE of the incident card's muted line in
              AlertingInbox.tsx: an INCIDENT has three mute states, an ALERT RULE
              two, because `is_rule_muted()` (backend `_alerting_monitors.py`)
              returns FALSE the moment `muted_until` is NULL. So `muted &&
              !muted_until` cannot occur here; the second condition is type
              narrowing, not a second case. Do not add a "muted, no end" branch —
              a rule's permanent lever is its `enabled` switch. */}
          {rule.muted && rule.muted_until && (
            <span className="pl-6">
              <Chip tone="warning" size="xs" icon={<BellOff aria-hidden="true" className="size-3" />}>
                {`muted until ${formatDateTime(rule.muted_until)}`}
              </Chip>
            </span>
          )}
          {/* Delivery health. `Never delivered` is a different fact from `last
              sent 3h ago`, and it followed the rule off the destination card
              rather than being dropped in the move. */}
          <span className="break-words pl-6 text-caption text-fg-tertiary">
            {ruleDeliveryHealthLabel(rule)}
          </span>
          {/* Where it routes, until `lg` gives it a column of its own. */}
          <span className="flex min-w-0 items-center gap-1 pl-6 text-caption lg:hidden text-fg-tertiary">
            {destinationType && <ChannelGlyph type={destinationType} aria-hidden="true" className="size-3 shrink-0" />}
            <span className="truncate">{`Routes to ${rule.destination_name}${channel ? ` (${channel})` : ''}`}</span>
          </span>
        </span>
        <span role="cell" className="flex min-w-0 basis-full flex-col gap-0.5 pl-6 md:basis-auto md:pl-0">
          <span className="tnum break-words text-body-sm text-fg">{condition}</span>
          {/* Clamped: a rule watching every drift kind wrapped to five lines and
              made its row three times as tall as its neighbours. The full list
              is the tooltip and the expanded settings. */}
          <span className="line-clamp-2 break-words text-caption text-fg-tertiary" title={watches}>{watches}</span>
        </span>
        <span role="cell" className="hidden min-w-0 items-center gap-1.5 lg:flex">
          {/* The channel's icon rather than a raw `demo_sink` chip, and the
              name on one line. */}
          {destinationType && (
            <ChannelGlyph
              type={destinationType}
              aria-label={channel ?? undefined}
              role="img"
              className="size-3.5 shrink-0"
              style={{ color: 'var(--fg-subtle)' }}
            />
          )}
          <span
            className="truncate text-caption text-fg-tertiary"
            title={`Routes to the "${rule.destination_name}" destination`}
          >
            {rule.destination_name}
          </span>
        </span>
        {/* On a phone, state, last fired and the actions share the card's
            last line. */}
        <span role="cell" className="pl-6 md:pl-0">
          {state ? (
            <Chip tone={tone} size="xs">{STATUS_LABEL[state.status]}</Chip>
          ) : (
            <span className="text-caption text-fg-tertiary">—</span>
          )}
        </span>
        <span role="cell" className="tnum truncate pl-6 text-caption max-md:min-w-0 max-md:flex-1 md:pl-0 text-fg-tertiary">
          {state?.last_anomaly_at
            ? <><span className="md:hidden">Last fired </span>{formatRelativeTime(state.last_anomaly_at)}</>
            : '—'}
        </span>
        <span role="cell" className="ml-auto flex shrink-0 items-center justify-end gap-1.5">
          {canWrite && (
            <Switch
              checked={rule.enabled}
              disabled={isTogglePending}
              onCheckedChange={onToggle}
              aria-label={`Toggle ${rule.name}`}
            />
          )}
          {canWrite && (
            <IconButton
              variant="ghost"
              label={`Edit rule ${rule.name}`}
              onClick={onEdit}
            >
              <Pencil aria-hidden="true" />
            </IconButton>
          )}
          {/* Exactly one rule coaches the simulate step: the seeded firing rule,
              whose window is guaranteed to hold anomalies. Replay sits in the
              editor's menu, so the mark points at the menu. The span is the
              anchor: the mark clones its ref onto its child, and RuleActionsMenu
              takes none, so the step read as "not visible" beside the menu. */}
          <ScenarioCoachMark
            step="alerting/simulate"
            when={rule.name === SCENARIO_SEEDED.firingRuleName}
          >
            <span className="inline-flex">
              {canWrite ? (
                <RuleActionsMenu
                  ruleName={rule.name}
                  muted={rule.muted}
                  isMutePending={isMutePending}
                  isDeletePending={isDeletePending}
                  deleteImpact={describeDeletionImpact(rule.total_deliveries, rule.incident_count)}
                  onMute={onMute}
                  onReplay={onReplay}
                  onDelete={onDelete}
                />
              ) : (
                // Replay stays for everyone: it is the one control here the API
                // does not gate, because it saves nothing (backend alerting.py has
                // no EditorUserDep on /simulate). A viewer has nothing else to put
                // in a menu, so it is a labelled button.
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={onReplay}
                  aria-label={`Replay ${rule.name}`}
                >
                  <History aria-hidden="true" />
                  Replay
                </Button>
              )}
            </span>
          </ScenarioCoachMark>
        </span>
      </div>

      {expanded && (
        <div
          role="row"
          id={settingsId}
          aria-label={`Settings for ${rule.name}`}
          className="border-b px-4 py-3 last:border-0 border-border-subtle bg-bg-sunken"
        >
          {/* Every setting labelled, because the whole block used to be a single
              wrapped run of unlabelled spans in which no individual value could be
              found without reading all of them.

              One cell spanning all six columns, and a wrapper around the list
              rather than `role="cell"` ON the <dl>: that role replaced the list's
              own, which left every <dt>/<dd> without the parent they require,
              and a one-cell row in a six-column table was announced as sitting
              under "Rule" alone. */}
          <div role="cell" aria-colspan={6}>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3 lg:grid-cols-4">
              <RuleSetting
                label="Scan"
                value={scanSettingLabel(rule.scan_config_id, scans, scansLoaded, scansFailed)}
              />
              <RuleSetting label="Scopes" value={scopeSummary(rule) || 'none'} />
              <RuleSetting label="Direction" value={directionSummary(rule) || 'none'} />
              <RuleSetting label="Cooldown" value={formatCooldown(rule.cooldown_minutes)} />
              <RuleSetting label="Min %" value={String(rule.min_percent_delta)} />
              <RuleSetting label="Min Δ" value={String(rule.min_absolute_delta)} />
              <RuleSetting label="Min expected" value={String(rule.min_expected_count)} />
              <RuleSetting
                label="Message"
                value={!rule.message_template || isDefaultMessageTemplate(rule.message_template, rule.message_format)
                  ? `default (${rule.message_format})`
                  : `custom (${rule.message_format})`}
              />
              {rule.notify_owners && (
                <RuleSetting label="Owners" value="also emailed" />
              )}
              {!!rule.filters.length && (
                <RuleSetting
                  label="Filters"
                  value={countOf(rule.filters.length, 'filter', 'filters')}
                />
              )}
            </dl>
          </div>
        </div>
      )}
    </>
  )
}

/** One rule setting, labelled. */
function RuleSetting({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="micro-label text-fg-tertiary">{label}</dt>
      <dd className="break-words text-body-sm text-foreground">{value}</dd>
    </div>
  )
}
