import { ChevronRight } from 'lucide-react'
import { examplePlaceholder } from '@/components/forms/placeholders'
import {
  Field,
  NativeSelect,
  SCard,
  TextArea,
  TextInput,
  type SelectOption,
} from '@/components/settings/kit'
import { Button } from '@/components/ui/button'
import { errorAria, type FieldErrors } from '@/lib/fieldErrors'
import { METRIC_STATUSES, METRIC_STATUS_LABEL, type MetricStatus } from '@/types'
import { ColorSwatches } from '../ColorSwatches'
import type { MetricDraft } from '../metricDraft'
import { STATUS_HINT, UNIT_SUGGESTIONS } from './metricFormHelpers'

interface MetricDetailsSectionProps {
  isNew: boolean
  draft: MetricDraft
  fieldErrors: FieldErrors
  unitAutoSet: boolean
  ownerOptions: SelectOption[]
  moreOpen: boolean
  onToggleMore: () => void
  onDisplayNameChange: (value: string) => void
  onNameChange: (value: string) => void
  onUnitChange: (value: string) => void
  onPatch: (patch: Partial<MetricDraft>) => void
}

export function MetricDetailsSection({
  isNew,
  draft,
  fieldErrors,
  unitAutoSet,
  ownerOptions,
  moreOpen,
  onToggleMore,
  onDisplayNameChange,
  onNameChange,
  onUnitChange,
  onPatch,
}: MetricDetailsSectionProps) {
  return (
    <SCard title="Details">
      <Field
        label="Display name"
        htmlFor="metric-display-name"
        required
        error={fieldErrors['metric-display-name']}
        announceError={false}
      >
        <TextInput
          id="metric-display-name"
          value={draft.displayName}
          onChange={onDisplayNameChange}
          placeholder={examplePlaceholder('Checkout conversion')}
          aria-required
          {...errorAria(fieldErrors, 'metric-display-name')}
        />
      </Field>
      {isNew && (
        <Field
          label="Internal name"
          htmlFor="metric-name"
          required
          hint="Stable identifier used in queries. Filled in from the display name."
          error={fieldErrors['metric-name']}
          announceError={false}
        >
          <TextInput
            id="metric-name"
            value={draft.name}
            onChange={onNameChange}
            mono
            placeholder={examplePlaceholder('checkout_conversion')}
            aria-required
            {...errorAria(fieldErrors, 'metric-name')}
          />
        </Field>
      )}
      {!isNew && (
        // After creation this row holds the name as text, not a
        // control: `false` names it as a group.
        <Field label="Internal name" htmlFor={false} hint="Can't be changed after creation.">
          <div className="mono text-body text-fg">
            {draft.name}
          </div>
        </Field>
      )}
      <Field
        label="Unit"
        htmlFor="metric-unit"
        error={fieldErrors['metric-unit']}
        announceError={false}
        hint={
          unitAutoSet && draft.unit === '%'
            ? 'Set to % for a ratio. Ratios with % display as percentages (0.08 → 8%).'
            : 'Shown after the value. Ratios with % display as percentages (0.08 → 8%).'
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-[120px]">
            <TextInput
              id="metric-unit"
              value={draft.unit}
              onChange={onUnitChange}
              placeholder={examplePlaceholder('%')}
              {...errorAria(fieldErrors, 'metric-unit')}
            />
          </div>
          {UNIT_SUGGESTIONS.map(unit => (
            <Button
              key={unit}
              type="button"
              variant="outline"
              size="xs"
              aria-pressed={draft.unit === unit}
              aria-label={`Use unit ${unit}`}
              onClick={() => onUnitChange(unit)}
            >
              {unit}
            </Button>
          ))}
        </div>
      </Field>
      {/* Who answers for the numbers, shown as an avatar in the catalog. */}
      <Field label="Owner" htmlFor="metric-owner" last={isNew}>
        <NativeSelect
          id="metric-owner"
          value={draft.ownerId}
          onChange={value => onPatch({ ownerId: value })}
          options={ownerOptions}
        />
      </Field>
      {/* On create the Save buttons choose the status; an edit
          keeps the select, with what each status means. */}
      {!isNew && (
        <Field label="Status" htmlFor="metric-status" hint={STATUS_HINT} last>
          <NativeSelect
            id="metric-status"
            value={draft.status}
            onChange={value => onPatch({ status: value as MetricStatus })}
            options={METRIC_STATUSES.map(s => ({ value: s, label: METRIC_STATUS_LABEL[s] }))}
          />
        </Field>
      )}
      {/* Less-used fields, folded. The content stays mounted,
          only hidden: the fields keep their values and labels, and the
          fold opens itself for a field with a problem. */}
      <button
        type="button"
        aria-expanded={moreOpen}
        aria-controls="metric-more-options"
        onClick={onToggleMore}
        className="flex w-full items-center gap-2 px-4 py-[13px] text-left transition-colors hover:bg-[var(--surface-hover)] border-t border-border-subtle"
      >
        <ChevronRight
          size={14}
          aria-hidden="true"
          className="shrink-0 transition-transform text-fg-tertiary"
          style={{ transform: moreOpen ? 'rotate(90deg)' : undefined }}
        />
        <span className="text-body font-medium text-fg">
          More options
        </span>
        <span className="ml-auto text-caption text-fg-tertiary">
          Description, color
        </span>
      </button>
      <div
        id="metric-more-options"
        hidden={!moreOpen}
        className="border-t border-border-subtle"
      >
        <Field label="Description" htmlFor="metric-description">
          <TextArea
            id="metric-description"
            value={draft.description}
            onChange={value => onPatch({ description: value })}
            rows={2}
            placeholder="What does this metric measure?"
          />
        </Field>
        <Field label="Color" htmlFor={false} last>
          <ColorSwatches
            value={draft.color}
            onChange={value => onPatch({ color: value })}
            inputId="metric-color"
          />
        </Field>
      </div>
    </SCard>
  )
}
