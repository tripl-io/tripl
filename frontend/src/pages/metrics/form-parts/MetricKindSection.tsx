import { Link } from 'react-router-dom'
import { Activity, AlertTriangle, Code2, Table2 } from 'lucide-react'
import { Field, RadioCards, SCard, type RadioCardOption } from '@/components/settings/kit'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import type { MetricKind } from '@/types'
import { DEFINITION_CHANGE_MESSAGE } from './metricFormHelpers'

// What each kind measures and what it needs, in the words of the person
// choosing, most approachable first. The stored kind names stay in the
// catalog's chips and filters. A kind the project cannot complete yet says so
// on its card, before it is picked.
function kindOptions({
  noEvents,
  noFactTables,
}: {
  noEvents: boolean
  noFactTables: boolean
}): (RadioCardOption & { value: MetricKind })[] {
  return [
    {
      value: 'event_composition',
      label: 'From tracked events',
      description: noEvents
        ? 'Count an event, or divide one event by another. No events are tracked in this project yet.'
        : 'Count an event, or divide one event by another (e.g. checkout conversion). No SQL needed.',
      dimmed: noEvents,
      icon: <Activity size={14} aria-hidden="true" className="text-fg-secondary" />,
    },
    {
      value: 'fact',
      label: 'From a fact table',
      description: noFactTables
        ? 'Sum, average or count rows of a reusable warehouse table. This project has no fact tables yet.'
        : 'Sum, average or count rows of a reusable warehouse table (e.g. revenue). Needs a fact table.',
      dimmed: noFactTables,
      icon: <Table2 size={14} aria-hidden="true" className="text-fg-secondary" />,
    },
    {
      value: 'sql',
      label: 'Custom SQL',
      description: 'Write a query that returns a time column and a value. For analysts.',
      icon: <Code2 size={14} aria-hidden="true" className="text-fg-secondary" />,
    },
  ]
}

/**
 * Shown on an edit once the definition differs from the saved one, so the
 * consequence is visible before Save rather than only in the confirm.
 */
export function DefinitionChangeNotice() {
  return (
    <div
      role="status"
      className="mb-[18px] flex items-start gap-2 rounded-card border px-4 py-3 text-body-sm text-fg"
      style={{
        background: 'var(--warning-soft, var(--bg-sunken))',
        borderColor: 'color-mix(in oklab, var(--warning, var(--border)) 40%, var(--border))',
      }}
    >
      <AlertTriangle size={14} className="mt-px shrink-0 text-warning" aria-hidden="true" />
      <span>{DEFINITION_CHANGE_MESSAGE}</span>
    </div>
  )
}

interface MetricKindSectionProps {
  slug: string
  isNew: boolean
  kind: MetricKind
  noEvents: boolean
  noFactTables: boolean
  onChangeKind: (next: MetricKind) => void
}

export function MetricKindSection({
  slug,
  isNew,
  kind,
  noEvents,
  noFactTables,
  onChangeKind,
}: MetricKindSectionProps) {
  return (
    // What the metric measures comes first: the kind decides every
    // field below it, the unit included. One column, full
    // width — kit Field spends a fixed 232px on its label gutter from
    // `sm` up, so nothing narrower than the page leaves a usable
    // control.
    <SCard title="What to measure" description="Where the metric's value comes from.">
      <Field label="Metric kind" stacked last>
        <RadioCards
          groupLabel="Metric kind"
          value={kind}
          onChange={value => onChangeKind(value as MetricKind)}
          options={kindOptions({ noEvents, noFactTables })}
        />
        {/* The way to the missing prerequisite, under the cards that
            need it: a link cannot sit inside a radio card. */}
        {isNew && (noEvents || noFactTables) && (
          <p className="mt-[8px] text-caption text-fg-tertiary">
            {noEvents && (
              <>
                No events yet.{' '}
                <Link to={projectPath(currentOrgSlug(), slug, '/events')} className="underline underline-offset-2 text-fg">
                  Add events
                </Link>
                {noFactTables ? ' · ' : null}
              </>
            )}
            {noFactTables && (
              <>
                No fact tables yet.{' '}
                <Link
                  to={projectPath(currentOrgSlug(), slug, '/metrics/fact-tables/new')}
                  className="underline underline-offset-2 text-fg"
                >
                  Create one
                </Link>
              </>
            )}
          </p>
        )}
      </Field>
    </SCard>
  )
}
