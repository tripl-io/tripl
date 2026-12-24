import { Play } from 'lucide-react'
import { useDataSourceSchema } from '@/hooks/useDataSourceSchema'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ErrorState } from '@/components/error-state'
import { CreateMissingFieldsButton } from './CreateMissingFieldsButton'
import { ScanCausalNote } from './ScanCausalNote'
import { ScanPreviewPanel } from './ScanPreviewPanel'
import { PresetColumnFields, SetupPresetChoice } from './ScanSetupPresetFields'
import { JsonStringColumnsPicker } from './JsonStringColumnsPicker'
import { ScanTablePicker } from './ScanTablePicker'
import { LazySqlEditor } from '@/components/sql-editor-lazy'
import { Field, NativeSelect, SCard } from '@/components/settings/kit'
import { FieldError } from '@/components/forms/FieldError'
import { sqlPlaceholder } from '@/components/forms/placeholders'
import { invalidAria } from '@/components/forms/validation'
import {
  MONITORING_INCOMPLETE_TITLE,
  hasEventTarget,
  scanFormBlocker,
} from './useScanForm'
import {
  INTERVAL_OPTIONS,
  MODE_OPTIONS,
  openNamingControl,
  type SectionProps,
} from './sections-parts/sectionTypes'

export {
  AppVersionSection,
  EventNamingSection,
  LimitsSection,
  MetricsDriftSection,
  NewEventsSection,
} from './sections-parts/SecondarySections'

/**
 * Everything a scan cannot be created without, always visible: what the scan
 * does, where it reads from, the time column that bounds every run, and — in
 * Catalog + monitoring only — the schedule that, together with that column,
 * decides whether the dispatcher ever picks the config up.
 */
export function ScanEssentialsSection({
  form,
  slug,
  dataSources,
  eventTypes,
  sourceLocked,
  readOnly = false,
}: SectionProps) {
  const {
    state, set, preview, dryRun, dryRunStale,
    setBaseQuery, setDataSourceId, setEventTypeColumn, setTimeColumn, setInterval, setSetupPreset,
    previewMut, dryRunMut, loadPreview, runDryRun, previewParseStale, toggleJsonStringColumn,
  } = form
  const monitoring = state.mode === 'monitoring'
  const preset = state.setupPreset === 'event_properties'
  /**
   * Whether the monitoring pair is the FIRST thing standing between this draft
   * and a saved scan — the gate on both warnings below.
   *
   * A new scan opens on Catalog + monitoring with neither field set, so both
   * used to render on first paint: two red blocks on a form nobody had typed
   * into yet, the first of them pointing at a select the form had not enabled
   * (its options are the preview's columns). People stop reading a warning that
   * fires on the ordinary path, and these are the two that later mean "this scan
   * will never collect anything".
   *
   * `scanFormBlocker` already orders the requirements the way the form asks for
   * them, so reusing it costs nothing and cannot drift from the disabled Create
   * button's own reason. It also keeps the case that matters loud: a saved
   * never-dispatched config has its name, source, query and naming answered
   * already, so its edit form flags the missing time column immediately.
   */
  const monitoringPairIsNext = scanFormBlocker(state) === MONITORING_INCOMPLETE_TITLE
  // Kept on screen when it already holds a value even under an explicit event
  // type, so a saved config's column is never both invisible and unremovable.
  const namesEventsFromColumn = !state.eventTypeId || Boolean(state.eventTypeColumn)
  const selectedSource = dataSources.find(ds => ds.id === state.dataSourceId)
  const sourceName = selectedSource?.name ?? ''
  const { data: schemaData } = useDataSourceSchema(readOnly ? undefined : state.dataSourceId || undefined)

  // A saved config opens its edit form before any preview has been loaded, so
  // the column list is empty and a <select> whose value matches no option shows
  // its placeholder instead. That made an existing time column read as "not
  // set" on the one screen a user checks — so the saved value is always among
  // the choices, whether or not a preview has named it.
  const previewColumns = preview?.columns.map(column => column.name) ?? []
  const withSaved = (saved: string) =>
    saved && !previewColumns.includes(saved) ? [saved, ...previewColumns] : previewColumns
  const timeColumnChoices = withSaved(state.timeColumn)
  const eventTypeColumnChoices = withSaved(state.eventTypeColumn)

  return (
    // A real title: the card used to open with an empty one, and the mode
    // legend sat in the fieldset's border slot, flush with the card's top edge.
    // Floated, the legend lays out inside the padding like any label (#247).
    <SCard title="Source and schedule">
      <fieldset
        data-testid="scan-mode"
        className="border-b px-4 py-4 border-border-subtle"
      >
        <legend className="float-left mb-2 w-full text-body font-medium text-fg">
          What this scan does
        </legend>
        <div className="clear-both flex flex-col gap-2">
          {MODE_OPTIONS.map(option => (
            <div
              key={option.value}
              className="flex items-start gap-2.5 rounded-lg border p-3"
              style={{
                borderColor: state.mode === option.value ? 'var(--accent)' : 'var(--border-subtle)',
              }}
            >
              <input
                type="radio"
                id={`scan-mode-${option.value}`}
                name="scan-mode"
                className="mt-0.5"
                value={option.value}
                checked={state.mode === option.value}
                aria-describedby={`scan-mode-${option.value}-description`}
                onChange={() => set('mode', option.value)}
              />
              <div className="min-w-0">
                <label
                  htmlFor={`scan-mode-${option.value}`}
                  className="block text-body font-medium text-fg"
                >
                  {option.label}
                </label>
                <p
                  id={`scan-mode-${option.value}-description`}
                  className="mt-0.5 text-body-sm leading-snug text-fg-tertiary"
                >
                  {option.description}
                </p>
              </div>
            </div>
          ))}
        </div>
      </fieldset>

      {/* Next sibling of the mode radio: only what its description lacks,
          so Catalog only has none (#247). */}
      {monitoring && (
        <div className="border-b px-4 pb-4 border-border-subtle">
          <ScanCausalNote variant="form" mode={state.mode} />
        </div>
      )}

      <Field label="Name" htmlFor="scan-name" required>
        <Input
          id="scan-name"
          value={state.name}
          onChange={e => set('name', e.target.value)}
          placeholder="e.g. Main events scan"
        />
      </Field>
      <Field label="Data source" htmlFor="scan-data-source" required>
        {sourceLocked ? (
          <Input id="scan-data-source" value={sourceName} disabled className="max-w-field" />
        ) : (
          <NativeSelect
            id="scan-data-source"
            value={state.dataSourceId}
            onChange={setDataSourceId}
            options={[
              { value: '', label: 'Select…' },
              ...dataSources.map(ds => ({ value: ds.id, label: ds.name })),
            ]}
          />
        )}
      </Field>
      {/* Source, then table, then preview: a new scan reads a table without
          anyone writing SQL. A saved scan keeps its query as written. */}
      {!sourceLocked && !readOnly && (
        <ScanTablePicker
          tables={schemaData?.tables}
          dialect={selectedSource?.db_type}
          baseQuery={state.baseQuery}
          onBaseQueryChange={setBaseQuery}
        />
      )}
      {/* id={false}: SqlEditor is a CodeMirror contenteditable, not a labelable
          element — it names itself with ariaLabel below. */}
      <Field label="Base query" htmlFor={false} required hint="Used as a subquery. tripl wraps it to scan windows.">
        <LazySqlEditor
          ariaLabel="SQL base query"
          value={state.baseQuery}
          onChange={setBaseQuery}
          placeholder={sqlPlaceholder('The rows to scan, e.g.', 'SELECT * FROM analytics.events')}
          dialect={selectedSource?.db_type}
          tables={schemaData?.tables}
          readOnly={readOnly}
        />
      </Field>
      {/* The button loads the sample rows; the ANSWER it also computes is
          rendered at the foot of this card, after the fields that feed it. */}
      <Field
        label="Preview"
        // No control to point a label at — a button and, on failure, an error.
        htmlFor={false}
        hint="Loads sample rows so the pickers below can offer real columns. What this scan would create is answered underneath them."
      >
        <div className="flex flex-col gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="self-start"
            onClick={loadPreview}
            disabled={previewMut.isPending || !state.dataSourceId || !state.baseQuery.trim()}
          >
            <Play className="size-3" />
            {previewMut.isPending ? 'Loading…' : preview ? 'Reload preview' : 'Load preview'}
          </Button>
          {previewMut.isError && <ErrorState compact title="Preview failed" error={previewMut.error} />}
        </div>
      </Field>

      {/* How the table lays events out, before the naming questions: the
          Event + properties preset asks two columns instead of all of them. */}
      <SetupPresetChoice value={state.setupPreset} onChange={setSetupPreset} />
      {/* Both setups: a ticked text column is a JSON column from here on, so
          the preset's properties picker below offers it too. */}
      <JsonStringColumnsPicker
        preview={preview}
        selected={state.jsonStringColumns}
        dbType={selectedSource?.db_type}
        stale={previewParseStale}
        onToggle={toggleJsonStringColumn}
      />
      {preset && (
        <PresetColumnFields
          preview={preview}
          eventTypes={eventTypes}
          jsonStringColumns={state.jsonStringColumns}
          summaryStale={previewParseStale}
          eventNameColumn={state.eventNameColumn}
          propertiesColumn={state.propertiesColumn}
          eventTypeId={state.eventTypeId}
          onEventNameColumnChange={value => set('eventNameColumn', value)}
          onPropertiesColumnChange={value => set('propertiesColumn', value)}
          onEventTypeIdChange={value => set('eventTypeId', value)}
        />
      )}

      {/* "Where does the event name come from?" is ONE question, so it is asked
          in one place. It used to be split: an "Auto-detect" default here, and
          the column auto-detect actually reads hidden in a collapsed section
          whose header said to leave it alone. Nothing detected anything — with
          neither set, `run_scan` and the dry-run planner both abort, so every
          scan created on the defaults failed its first run. "Auto-detect" is
          gone with it; the empty option now names the answer it stands for. */}
      {!preset && (
        <Field
          label="Event type"
          htmlFor="scan-event-type"
          hint="Give every row the same event type, or leave it on 'Name events from a column' and pick the Event name column."
        >
          <NativeSelect
            id="scan-event-type"
            value={state.eventTypeId}
            onChange={value => set('eventTypeId', value)}
            options={[
              { value: '', label: 'Name events from a column' },
              ...eventTypes.map(et => ({ value: et.id, label: et.display_name })),
            ]}
          />
        </Field>
      )}
      {!preset && namesEventsFromColumn && (
        <Field
          label="Event name column"
          htmlFor="scan-event-type-column"
          required={!state.eventTypeId}
          hint={
            state.eventTypeId
              ? 'The Event type above names these events, so this column names nothing — and it never becomes an event field either. Clear it if you did not mean to set it.'
              : "The column each row's event name is in. Every distinct value becomes its own event type."
          }
        >
          {/* The empty option is selectable only when an Event type carries
              the naming instead — otherwise clearing it would leave the scan
              unable to name a thing, which is the state this field exists
              to prevent. */}
          <NativeSelect
            id="scan-event-type-column"
            value={state.eventTypeColumn}
            onChange={setEventTypeColumn}
            disabled={!preview}
            {...invalidAria(
              'scan-event-type-column',
              preview && !state.eventTypeColumn && !state.eventTypeId,
            )}
            options={[
              {
                value: '',
                label: preview ? (state.eventTypeId ? 'None' : 'Choose a column') : 'Load preview first',
                disabled: !state.eventTypeId,
              },
              ...eventTypeColumnChoices,
            ]}
          />
          {/* Only once the column list exists: before that the select is
              disabled and the user is being flagged for not doing something the
              form has not let them do yet. The disabled Create button carries
              the gate in the meantime. */}
          {/* Red: it blocks Create. */}
          <FieldError
            inputId="scan-event-type-column"
            announce
            message={
              preview && !state.eventTypeColumn && !state.eventTypeId
                ? 'Pick the column your event names are in — without it this scan cannot name a single event, and every run fails.'
                : null
            }
          />
        </Field>
      )}
      {/* The time column is asked for in BOTH modes, because it does two jobs and
          only one of them is monitoring: it buckets metric points, and it bounds
          every run to Limits → Lookback (hours). Catalog only drops the SCHEDULE
          — that alone is what makes a config catalog-only, since the dispatcher
          selects on `time_column IS NOT NULL AND interval IS NOT NULL`. Hiding
          this field in Catalog only is what let an unrelated edit null a saved
          column and hand the next run an unbounded full-table read. In Catalog
          only it is optional and says what leaving it empty costs; there is no
          warning, because empty is a legitimate answer there. */}
      <Field
        label="Time column"
        htmlFor="scan-time-column"
        required={monitoring}
        optional={!monitoring}
        hint={
          monitoring
            ? 'The timestamp tripl buckets metric points by. Required for monitoring.'
            : 'Bounds each run to the lookback window under Limits — without one, every run reads everything the base query returns.'
        }
        last={!monitoring && !preview}
      >
        {/* Monitoring cannot proceed on the empty option, so it stays a
            disabled placeholder there; Catalog only needs it selectable, or a
            time column could be set and never removed again. */}
        <NativeSelect
          id="scan-time-column"
          value={state.timeColumn}
          onChange={setTimeColumn}
          disabled={!preview}
          {...invalidAria('scan-time-column', monitoringPairIsNext && !state.timeColumn)}
          options={[
            {
              value: '',
              label: preview
                ? monitoring
                  ? 'Choose a time column'
                  : 'No time column — read the whole query'
                : 'Load preview first',
              disabled: monitoring,
            },
            ...timeColumnChoices,
          ]}
        />
        {/* A FieldError like its siblings, so the id wiring is shared. Without a
            preview the select is disabled ("Load preview first"), so the
            message names the step that IS available; an explicit Event type
            or a saved never-dispatched config reaches this branch too. */}
        <FieldError
          inputId="scan-time-column"
          announce
          message={
            monitoringPairIsNext && !state.timeColumn
              ? preview
                ? 'Pick a time column — monitoring buckets metric points by it.'
                : 'Load a preview to choose a time column — monitoring needs one.'
              : null
          }
        />
      </Field>
      {monitoring && (
        <Field label="Schedule" htmlFor="scan-interval" required hint="How often this scan runs." last={!preview}>
          <NativeSelect
            id="scan-interval"
            value={state.interval}
            onChange={setInterval}
            {...invalidAria('scan-interval', monitoringPairIsNext && !state.interval)}
            options={[{ value: '', label: 'Choose a schedule', disabled: true }, ...INTERVAL_OPTIONS]}
          />
          <FieldError
            inputId="scan-interval"
            announce
            message={
              monitoringPairIsNext && !state.interval
                ? 'Pick a schedule — monitoring needs one to record metric points.'
                : null
            }
          />
        </Field>
      )}

      {/* Last in the card, because it is the only thing here that is an ANSWER
          rather than a question — and because a dry run describes one specific
          draft. `toDryRunRequest` carries the time column (it is what the scan
          window is computed from), so with this panel above the Time column
          field, the sequence the form itself demands was: check → scroll down →
          pick the time column the form is asking for in red → and the answer
          just given turns to "The form changed since this check ran". Every
          monitoring scan, every time, until the user learns to ignore the one
          banner that also catches a genuinely broken event name format.
          Everything the request is built from that is still below this point
          lives in a collapsed section, where an edit is deliberate and staling
          the answer is the banner doing its job. */}
      {preview && (
        <div data-testid="scan-preview-panel" className="space-y-3 px-4 py-4">
          <ScanPreviewPanel
            preview={preview}
            dryRun={dryRun}
            dryRunStale={dryRunStale}
            dryRunPending={dryRunMut.isPending}
            dryRunError={dryRunMut.isError ? dryRunMut.error : null}
            eventTargetMissing={!hasEventTarget(state)}
            onRecheck={runDryRun}
            onFixNaming={openNamingControl}
            slug={slug}
          />
          {/* Directly under the answer it acts on, and driven by the same
              `unmapped_columns` the panel just listed — it used to sit hundreds
              of pixels higher, computing its own reserved set, so the two could
              and did disagree about the same columns on the same screen. Hidden
              while the answer is stale: those column names belong to the draft
              the dry run ran on, which is no longer this one. */}
          {/* The preset creates its own two fields when it runs. */}
          {dryRun && !dryRunStale && state.eventTypeId && !preset && (
            <CreateMissingFieldsButton
              slug={slug}
              eventType={eventTypes.find(et => et.id === state.eventTypeId)}
              preview={preview}
              unmappedColumns={dryRun.unmapped_columns}
              // Re-ask so the list names only what is still unmapped.
              onCreated={runDryRun}
            />
          )}
        </div>
      )}
    </SCard>
  )
}
