import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronDown } from 'lucide-react'
import type { ShadowEvent } from '@/api/reconciliation'
import { NativeSelect } from '@/components/settings/kit'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { Chip } from '@/components/primitives/chip'
import { EventName } from '@/components/event-name'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { formatRelativeTime } from '@/lib/datetime'
import { formatNumber } from '@/lib/format'
import { countOf } from '@/lib/plural'
import { eventNameLabel } from '@/lib/eventName'
import { currentOrgSlug, projectPath } from '@/lib/navigation'

/** The rows the collector saw for this identity, one small key/value list each. */
function ShadowSamples({ id, samples }: { id: string; samples: ReadonlyArray<Record<string, string>> }) {
  return (
    <ul id={id} className="flex flex-col gap-1.5" aria-label="Sample properties">
      {samples.map((sample, index) => (
        <li
          key={index}
          className="rounded-md border px-2.5 py-1.5 border-border-subtle bg-bg-sunken"
        >
          <dl className="grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-caption">
            {Object.entries(sample).map(([key, value]) => (
              <Fragment key={key}>
                <dt className="mono truncate text-fg-tertiary">{key}</dt>
                <dd className="mono break-all text-fg">{value}</dd>
              </Fragment>
            ))}
          </dl>
        </li>
      ))}
    </ul>
  )
}

export function ShadowRow({
  item,
  slug,
  isActing,
  needsEventTypeSelect,
  eventTypes,
  selectedEventTypeId,
  error,
  onAccept,
  onDismiss,
  onSelectEventType,
  onConfirm,
  onCancel,
  confirmDisabled,
  selected = false,
  selectDisabled = false,
  onToggleSelect,
}: {
  item: ShadowEvent
  slug: string | undefined
  isActing: boolean
  needsEventTypeSelect: boolean
  eventTypes: ReadonlyArray<{ id: string; display_name: string }>
  selectedEventTypeId: string
  error?: string
  /** Omitted for a viewer, as is `onDismiss`. */
  onAccept?: () => void
  onDismiss?: () => void
  onSelectEventType: (value: string) => void
  onConfirm: () => void
  onCancel: () => void
  confirmDisabled: boolean
  selected?: boolean
  selectDisabled?: boolean
  /** Omitted when the row cannot be bulk-selected (a viewer, a resolved row). */
  onToggleSelect?: () => void
}) {
  const [samplesOpen, setSamplesOpen] = useState(false)
  const samples = item.sample_properties ?? []
  const samplesId = `shadow-samples-${item.id}`
  return (
    // Row height follows the Density setting.
    <div
      className="flex min-h-(--row-h) flex-col justify-center gap-2 border-t px-4 py-2 border-border-subtle"
    >
      {/* One line from sm up. On a phone the type and the actions wrap under
          the name, which otherwise shrank to a ~90px column of metadata. */}
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 sm:flex-nowrap">
        {onToggleSelect && (
          <Checkbox
            checked={selected}
            onCheckedChange={onToggleSelect}
            disabled={selectDisabled}
            aria-label={`Select ${eventNameLabel(item.event_name)}`}
          />
        )}
        {/* The phone basis leaves room for the checkbox (16px + the 10px gap)
            and nothing else, so the group after it starts a line of its own. */}
        <div className="min-w-0 flex-1 max-sm:basis-[calc(100%-1.625rem)]">
          <span className="mono text-body-sm text-fg">
            <EventName name={item.event_name} />
          </span>
          {/* Each separator opens the item after it, so a wrapped line
              starts with "·" instead of leaving one dangling at the end of
              the line above. The scan links to where it was seen. */}
          <div
            className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-micro [&>*+*]:before:mr-1.5 [&>*+*]:before:content-['·'] text-fg-tertiary"
          >
            {slug ? (
              <Link to={projectPath(currentOrgSlug(), slug, `/scans/${item.scan_config_id}`)} className="hover:underline">
                {item.scan_config_name}
              </Link>
            ) : (
              <span>{item.scan_config_name}</span>
            )}
            <span className="tnum">{formatNumber(item.observed_count)} seen</span>
            <span>last seen {formatRelativeTime(item.last_seen_at)}</span>
            {/* Nobody accepted it: a collection found the plan already had it. */}
            {item.auto_resolved && <span>auto-resolved: the plan already has this event</span>}
            {/* What the event looks like before it is accepted: the rows the
                latest collection saw for it. */}
            {samples.length > 0 && (
              // Never wrapped: its "·" is drawn inside it, and a wrapped label
              // left the dot stranded beside a two-line button.
              <button
                type="button"
                className="inline-flex items-center gap-0.5 whitespace-nowrap hover:underline"
                aria-expanded={samplesOpen}
                aria-controls={samplesId}
                onClick={() => setSamplesOpen(open => !open)}
              >
                {samplesOpen ? 'Hide samples' : `Show ${countOf(samples.length, 'sample', 'samples')}`}
                <ChevronDown
                  aria-hidden
                  className={`size-3 transition-transform ${samplesOpen ? 'rotate-180' : ''}`}
                />
              </button>
            )}
          </div>
        </div>
        {/* The type under the name on a phone, the actions at the right. */}
        <div
          className={`flex shrink-0 items-center gap-2.5 max-sm:w-full max-sm:justify-between${
            onToggleSelect ? ' max-sm:pl-6.5' : ''
          }`}
        >
          {item.event_type_name ? (
            // Labelled: a bare "Click" chip did not say it was the event type.
            <Chip variant="outline" size="xs">type: {item.event_type_name}</Chip>
          ) : (
            <span className="shrink-0 text-micro text-fg-tertiary">
              no type
            </span>
          )}
          {item.status === 'new' && onAccept && onDismiss && (
            <div className="flex shrink-0 gap-1.5">
              {/* Exactly one row coaches: the seeded shadow candidate. */}
              <ScenarioCoachMark
                step="reconcile/accept-shadow"
                when={item.event_name === SCENARIO_SEEDED.shadowCandidateName}
              >
                {/* Outline: a column of solid primaries down a long inbox left
                    no primary at all. The bulk "Accept N selected" is the
                    queue's action. */}
                <Button size="sm" variant="outline" disabled={isActing} onClick={onAccept}>
                  Accept
                </Button>
              </ScenarioCoachMark>
              <Button size="sm" variant="ghost" disabled={isActing} onClick={onDismiss}>
                Dismiss
              </Button>
            </div>
          )}
        </div>
      </div>
      {samplesOpen && samples.length > 0 && <ShadowSamples id={samplesId} samples={samples} />}
      {needsEventTypeSelect && (
        <div className="flex flex-wrap items-center gap-2">
          <label
            htmlFor={`event-type-select-${item.id}`}
            className="text-caption text-fg-tertiary"
          >
            Choose event type:
          </label>
          <NativeSelect
            id={`event-type-select-${item.id}`}
            size="sm"
            value={selectedEventTypeId}
            onChange={onSelectEventType}
            options={[
              { value: '', label: 'Select…', disabled: true },
              ...eventTypes.map((et) => ({ value: et.id, label: et.display_name })),
            ]}
          />
          <Button size="sm" variant="default" disabled={confirmDisabled} onClick={onConfirm}>
            Confirm
          </Button>
          <Button type="button" size="sm" variant="outline" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      )}
      {error && <span role="alert" className="text-caption text-destructive">{error}</span>}
    </div>
  )
}
