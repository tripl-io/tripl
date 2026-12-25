import { useState } from 'react'
import type { IntervalCode } from '@/types'
import { Input } from '@/components/ui/input'
import { Field, NativeSelect } from '@/components/settings/kit'
import { FieldError } from '@/components/forms/FieldError'
import { invalidAria } from '@/components/forms/validation'
import { AppVersionFields } from '../AppVersionFields'
import { DistributionDriftPicker } from '../DistributionDriftPicker'
import { EventGroupRulesEditor } from '../EventGroupRulesEditor'
import { JsonValuePathsPicker } from '../JsonValuePathsPicker'
import { MetricBreakdownPicker } from '../MetricBreakdownPicker'
import { rowCapHint, useRowLimitDefaults } from '../rowCapHints'
import { LIMITS_SECTION_ID } from '../scanErrorNextStep'
import { CHUNK_LABELS, eligibleChunkIntervals } from '../scanUtils'
import { CollapsibleSection, PreviewGate } from './CollapsibleSection'
import {
  NAMING_TOGGLE_ID,
  NO_LOOKBACK_WITHOUT_TIME_COLUMN,
  textFreeColumns,
  type SectionProps,
} from './sectionTypes'

export function EventNamingSection({ form, readOnly }: SectionProps) {
  const {
    state, set, preview, fieldErrors,
    toggleJsonValuePath, discoverJsonMut, discoverJsonPaths,
  } = form
  // Event + properties derives every field here from its two columns.
  if (state.setupPreset === 'event_properties') return null
  // "Event name column" is no longer here — it is half of the essentials'
  // "where does the event name come from?" question, and burying the field a
  // scan cannot run without behind a header saying to leave it alone is what
  // made every default scan fail. What is left is genuinely optional, so the
  // header can promise that leaving it alone works and be telling the truth.
  const defaultOpen = Boolean(
    state.eventNameFormat
    || state.cardinalityThreshold !== '100'
    || state.eventGroupRules.length
    || state.jsonValuePaths.length,
  )

  return (
    <CollapsibleSection
      readOnly={readOnly}
      title="Event names and grouping"
      toggleId={NAMING_TOGGLE_ID}
      explanation="Reshape the names tripl derives above — rewrite them from a template, collapse high-cardinality values, or merge several into one. Leave this alone and each name is used as it is."
      defaultOpen={defaultOpen}
    >
      <Field label="Event name format" htmlFor="scan-event-name-format" hint="Template, e.g. {action}:{category}.">
        <Input
          id="scan-event-name-format"
          value={state.eventNameFormat}
          onChange={e => set('eventNameFormat', e.target.value)}
          className="font-mono max-w-field"
          placeholder="e.g. {action}"
        />
      </Field>
      <Field
        label="Cardinality threshold"
        htmlFor="cardinality-threshold"
        hint="Columns with more distinct values than this are collapsed into a template like {country} instead of one event per value."
        last
      >
        <Input
          id="cardinality-threshold"
          type="number"
          min={1}
          value={state.cardinalityThreshold}
          onChange={e => set('cardinalityThreshold', e.target.value)}
          className="font-mono max-w-field"
          {...invalidAria('cardinality-threshold', fieldErrors.cardinalityThreshold)}
        />
        <FieldError id="cardinality-threshold-error" message={fieldErrors.cardinalityThreshold} />
      </Field>
      <div className="space-y-4 border-t px-4 py-4 border-border-subtle">
        <EventGroupRulesEditor
          rules={state.eventGroupRules}
          columns={preview?.columns}
          onChange={rules => set('eventGroupRules', rules)}
        />
        {preview ? (
          <JsonValuePathsPicker
            preview={preview}
            selectedJsonValuePaths={state.jsonValuePaths}
            onToggleJsonValuePath={toggleJsonValuePath}
            onDiscoverJsonPaths={discoverJsonPaths}
            isDiscoveringJsonPaths={discoverJsonMut.isPending}
            jsonPathsError={discoverJsonMut.error}
            jsonPathsDiscovered={discoverJsonMut.isSuccess}
          />
        ) : (
          <PreviewGate />
        )}
      </div>
    </CollapsibleSection>
  )
}

export function AppVersionSection({ form, readOnly }: SectionProps) {
  const { state, setAppVersionColumn, setPlatformColumn, set, preview, fieldErrors } = form
  const defaultOpen = Boolean(
    state.appVersionColumn
    || state.platformColumn
    || state.appVersionPrereleasePattern
    || state.appVersionActiveShareMin,
  )

  return (
    <CollapsibleSection
      readOnly={readOnly}
      title="App version"
      explanation="Attach an app release and platform to every event. Leave this alone if you do not ship versioned apps."
      defaultOpen={defaultOpen}
    >
      <AppVersionFields
        activeShareMinError={fieldErrors.appVersionActiveShareMin}
        columns={preview?.columns ?? null}
        appVersionColumn={state.appVersionColumn}
        prereleasePattern={state.appVersionPrereleasePattern}
        activeShareMin={state.appVersionActiveShareMin}
        platformColumn={state.platformColumn}
        onAppVersionColumnChange={setAppVersionColumn}
        onPrereleasePatternChange={value => set('appVersionPrereleasePattern', value)}
        onActiveShareMinChange={value => set('appVersionActiveShareMin', value)}
        onPlatformColumnChange={setPlatformColumn}
      />
    </CollapsibleSection>
  )
}

/** Rendered only in Catalog + monitoring — there are no metrics to break down otherwise. */
export function MetricsDriftSection({ form, readOnly }: SectionProps) {
  const {
    state, set, preview, fieldErrors,
    toggleMetricBreakdownColumn, toggleDistributionDriftField,
  } = form
  if (state.mode !== 'monitoring') return null

  const defaultOpen = Boolean(
    state.metricBreakdownColumns.length
    || state.distributionDriftFields.length
    || state.metricBreakdownValuesLimit,
  )

  return (
    <CollapsibleSection
      readOnly={readOnly}
      title="Metric breakdowns and drift"
      explanation="Extra columns or properties (JSON paths) to split metrics by, and those whose value mix you want watched for drift. Leave this alone to collect one series per event."
      defaultOpen={defaultOpen}
    >
      {/* Field rows like the essentials card and App version, so the section
          reads down the same label column instead of opening two bordered
          cards with their own stacked headings (#247). The pickers hold
          no single labelable control, so their rows name them as groups. */}
      {preview ? (
        <>
          <Field
            label="Metric breakdowns"
            htmlFor={false}
            hint="Each selected column or property gets its own series per value (e.g. one per platform), grouped in the warehouse."
          >
            <MetricBreakdownPicker
              columns={textFreeColumns(preview, state.jsonStringColumns)}
              selectedColumns={state.metricBreakdownColumns}
              eventTypeColumn={state.eventTypeColumn}
              timeColumn={state.timeColumn}
              appVersionColumn={state.appVersionColumn}
              platformColumn={state.platformColumn}
              onToggleColumn={toggleMetricBreakdownColumn}
              jsonColumns={preview.json_columns}
            />
          </Field>
          {/* The label matches SCAN_NUMERIC_FIELD_LABEL, which the blocked-save
              summary names this field by. */}
          <Field
            label="Value limit"
            htmlFor="breakdown-value-limit"
            hint="Keeps each breakdown's top values and aggregates the rest into Other. Empty means unlimited."
          >
            <Input
              id="breakdown-value-limit"
              type="number"
              min={1}
              value={state.metricBreakdownValuesLimit}
              onChange={e => set('metricBreakdownValuesLimit', e.target.value)}
              className="font-mono max-w-field"
              placeholder="Unlimited"
              {...invalidAria('breakdown-value-limit', fieldErrors.metricBreakdownValuesLimit)}
            />
            <FieldError inputId="breakdown-value-limit" message={fieldErrors.metricBreakdownValuesLimit} />
            {state.metricBreakdownColumns.length > 0 && !state.metricBreakdownValuesLimit && (
              <p className="mt-2 rounded-md border border-warning/40 bg-warning-soft px-3 py-2 text-body-sm text-warning">
                Unlimited breakdowns can be expensive for high-cardinality columns. Set a limit to keep top values and aggregate the rest into Other.
              </p>
            )}
          </Field>
          {/* Plain words first; "PSI" and "scalar" explained nothing to the
              reader choosing columns (#247). */}
          <Field
            label="Distribution drift"
            htmlFor={false}
            hint="tripl watches the mix of values in these columns (e.g. the share of iOS vs Android) and flags when it shifts from the usual pattern (population stability index)."
            last
          >
            <DistributionDriftPicker
              columns={textFreeColumns(preview, state.jsonStringColumns)}
              selectedFields={state.distributionDriftFields}
              eventTypeColumn={state.eventTypeColumn}
              timeColumn={state.timeColumn}
              appVersionColumn={state.appVersionColumn}
              platformColumn={state.platformColumn}
              onToggleField={toggleDistributionDriftField}
              jsonColumns={preview.json_columns}
            />
          </Field>
        </>
      ) : (
        <div className="px-4 py-4">
          <PreviewGate />
        </div>
      )}
    </CollapsibleSection>
  )
}

/** `autoCreateEvents` as the select's string value. */
const NEW_EVENTS_OPTIONS = [
  { value: 'catalog', label: 'Add them to the tracking plan, in review' },
  { value: 'inbox', label: 'Send them to the reconciliation inbox' },
] as const

export function NewEventsSection({ form, readOnly }: SectionProps) {
  const { state, set } = form
  const monitoring = state.mode === 'monitoring'
  let hint: string
  if (state.autoCreateEvents) {
    hint = 'Each one becomes an in-review event, for someone to approve or archive.'
  } else if (monitoring) {
    // Types and fields are still added: without them the volume is not counted.
    hint = 'No events are added; new event types and fields still are. Each metrics collection lists them under Reconciliation › Undocumented events, to accept or dismiss.'
  } else {
    // The inbox is filled by the metrics collection, which Catalog only never runs.
    hint = 'No events are added; new event types and fields still are, and each run reports how many events it left out. Only Catalog + monitoring collects metrics, which is what lists them in the reconciliation inbox.'
  }
  // The inbox keeps one row per event name, so a name several event types
  // share is listed once, under the type that carries most of its volume.
  if (!state.autoCreateEvents && state.eventTypeColumn) {
    hint += ' A name several event types share is listed once, under the type with the most volume.'
  }

  return (
    <CollapsibleSection
      readOnly={readOnly}
      title="New events"
      explanation="What a run does with events your plan does not have yet. Leave this alone to add each one to the tracking plan for review."
      // Open whenever it holds the non-default answer, so an inbox scan says so.
      defaultOpen={!state.autoCreateEvents}
    >
      <Field label="Events the plan does not have" htmlFor="scan-auto-create-events" hint={hint} last>
        <NativeSelect
          id="scan-auto-create-events"
          value={state.autoCreateEvents ? 'catalog' : 'inbox'}
          onChange={value => set('autoCreateEvents', value === 'catalog')}
          options={NEW_EVENTS_OPTIONS}
        />
      </Field>
    </CollapsibleSection>
  )
}

export function LimitsSection({ form, readOnly }: SectionProps) {
  const { state, set, fieldErrors } = form
  // The instance's real caps for the hints, else the shipped ones.
  const rowLimitDefaults = useRowLimitDefaults()
  const monitoring = state.mode === 'monitoring'
  // A create-page lookback of "24" is this form's own default, not a user choice,
  // so it must not spring the section open on every edit of a fresh config.
  const lookbackIsCustom = state.scanLookbackHours !== '' && state.scanLookbackHours !== '24'
  // Only count the two monitoring-only fields when they are on screen: a saved
  // chunk interval or metrics cap survives a switch to Catalog only (by design —
  // see toBackendPayload), and springing the section open to show neither of them
  // is a section that opens on nothing.
  const defaultOpen = Boolean(
    lookbackIsCustom
    || state.scanRowLimit
    || (monitoring && (state.chunkInterval || state.metricsRowLimit))
    // A value the save refuses must be on screen, or the blocker names a field
    // behind a chevron.
    || fieldErrors.scanLookbackHours
    || fieldErrors.scanRowLimit
    || fieldErrors.metricsRowLimit,
  )
  // A failed run's "Open Limits" link names this section (F15). The form also
  // renders outside a router (its tests, the edit dialog), so the hash comes
  // from the address bar rather than useLocation, which would throw there.
  const [linkedHere] = useState(
    () => typeof window !== 'undefined' && window.location.hash === `#${LIMITS_SECTION_ID}`,
  )

  return (
    <CollapsibleSection
      readOnly={readOnly}
      title="Limits"
      explanation="Caps on how much warehouse data each run reads. Leave these alone unless runs are slow or expensive."
      defaultOpen={defaultOpen || linkedHere}
      sectionId={LIMITS_SECTION_ID}
      revealOnMount={linkedHere}
    >
      {monitoring && state.interval && (
        <Field
          label="Replay chunk size"
          htmlFor="scan-chunk-interval"
          hint="Splits long replays into smaller warehouse queries. Must be at least as long as the schedule."
        >
          <NativeSelect
            id="scan-chunk-interval"
            value={state.chunkInterval}
            onChange={value => set('chunkInterval', value)}
            options={[
              { value: '', label: 'Whole window (no split)' },
              ...eligibleChunkIntervals(state.interval as IntervalCode).map(code => ({
                value: code,
                label: CHUNK_LABELS[code],
              })),
            ]}
          />
        </Field>
      )}
      {/* A lookback is the predicate `<time column> >= now() - N hours`, so with
          no time column there is no window to set: resolve_lookback_window
          returns None and the run reads everything the base query returns.
          Offering the input anyway would be a control that states a bound and
          applies none, so the field is replaced by the one sentence that says
          what is actually happening and where to change it. */}
      {state.timeColumn ? (
        <Field
          label="Lookback (hours)"
          htmlFor="scan-lookback-hours"
          // A blank lookback bounds nothing on Run now; only a scheduled
          // collection falls back to a window, its own.
          hint={`How far back each run reads, counted on ${state.timeColumn}. Empty means no limit: a run reads everything the base query returns${monitoring ? ', except scheduled collections, which read only the period they collect' : ''}.`}
        >
          <Input
            id="scan-lookback-hours"
            type="number"
            min={1}
            value={state.scanLookbackHours}
            onChange={e => set('scanLookbackHours', e.target.value)}
            className="font-mono max-w-field"
            placeholder="No limit"
            {...invalidAria('scan-lookback-hours', fieldErrors.scanLookbackHours)}
          />
          <FieldError id="scan-lookback-hours-error" message={fieldErrors.scanLookbackHours} />
        </Field>
      ) : (
        /* id={false}: this branch replaces the input with a sentence, so there is
           nothing here for a `<label htmlFor>` to point at. */
        <Field label="Lookback (hours)" htmlFor={false}>
          <p className="text-body-sm text-fg-tertiary">
            {NO_LOOKBACK_WITHOUT_TIME_COLUMN}
          </p>
        </Field>
      )}
      <Field label="Row cap per run" htmlFor="scan-row-limit" hint={rowCapHint('catalog', rowLimitDefaults)} last={!monitoring}>
        <Input
          id="scan-row-limit"
          type="number"
          min={1}
          value={state.scanRowLimit}
          onChange={e => set('scanRowLimit', e.target.value)}
          className="font-mono max-w-field"
          placeholder="Instance default"
          {...invalidAria('scan-row-limit', fieldErrors.scanRowLimit)}
        />
        <FieldError id="scan-row-limit-error" message={fieldErrors.scanRowLimit} />
      </Field>
      {/* A metrics run is `collect_metrics`, which the scheduler dispatches only
          for a config with both a schedule and a time column, so in Catalog only
          there are no metrics runs to cap — the same reason the breakdown section
          above is hidden outright rather than asked and ignored. Hidden, not
          cleared: `toBackendPayload` still sends `metrics_row_limit`, so a cap
          saved while monitoring survives a switch to Catalog only and comes back
          the moment monitoring does. */}
      {monitoring && (
        <Field label="Row cap per metrics run" htmlFor="scan-metrics-row-limit" hint={rowCapHint('metrics', rowLimitDefaults)} last>
          <Input
            id="scan-metrics-row-limit"
            type="number"
            min={1}
            value={state.metricsRowLimit}
            onChange={e => set('metricsRowLimit', e.target.value)}
            className="font-mono max-w-field"
            placeholder="Instance default"
            {...invalidAria('scan-metrics-row-limit', fieldErrors.metricsRowLimit)}
          />
          <FieldError id="scan-metrics-row-limit-error" message={fieldErrors.metricsRowLimit} />
        </Field>
      )}
    </CollapsibleSection>
  )
}
