import { useEffect, useId, useRef, useState, type ChangeEvent, type ReactNode } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { TriangleAlert } from "lucide-react"
import { anomalySettingsApi } from "@/api/anomalySettings"
import type { ProjectAnomalySettings } from "@/types"
import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/error-state"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { Panel } from "@/components/settings/kit"
import {
  PageSkeleton,
  ReadOnlyDefinition,
  ReadOnlyNotice,
  SectionSkeleton,
} from "@/components/states"
import { PageContainer } from "@/components/primitives/page-container"
import { PageHeader } from "@/components/primitives/page-header"
import { useUnsavedChangesGuard } from '@/hooks/useUnsavedChangesGuard'
import { useConfirm } from "@/hooks/useConfirm"
import { DETECTION_OFF_MESSAGE } from "@/pages/alerting/constants"
import { SILENT_ERROR_META } from "@/lib/errorFeedback"
import { useCanWriteProject } from "@/lib/permissions"
import { getErrorMessage } from '@/lib/utils'
import { anomalyScopeOverridesKey, projectAnomalySettingsKey } from '@/lib/queryKeys'
import { HolidayCalendarPanel } from './HolidayCalendarPanel'
import { DetectorDryRunPanel } from './DetectorDryRunPanel'
import { countOf } from '@/lib/plural'
import {
  boundsOf,
  draftOf,
  fieldError,
  NUMBER_FIELDS,
  hasErrors,
  patchOf,
  SCOPE_FIELDS,
  type DetectorDraft,
  type NumberKey,
  type ScopeKey,
} from './detectorDraft'

// How long the "Saved" hint stays up after a save lands.
const SAVED_HINT_MS = 2500

/**
 * A numeric detection setting, controlled by the card's one draft.
 *
 * These inputs used to fire a save on blur, next to a second copy of four of
 * them in the preview card with its own Save. Typing "168" into Baseline window
 * persisted 1, then 16, then 168 when it saved on change, and `Number('')` is
 * `0`, which is *valid* for `min_expected_count` and settling (0 = score
 * immediately, the very behaviour the allowance exists to prevent). Now every
 * field edits the draft and one Save writes the difference, so the preview
 * reads the same inputs and a half-typed number is never a live setting.
 *
 * A value outside `min`/`max` is refused here with the bound named, instead of
 * being sent to earn a 422, and the refused number STAYS in the box beside the
 * message so the reader can see what was rejected.
 */
function NumberField({
  id,
  value,
  min,
  max,
  step,
  error,
  onChange,
  describedBy,
}: {
  id: string
  value: string
  min?: number
  max?: number
  step?: string
  error: string | null
  onChange: (value: string) => void
  /** The field's one-line hint, so a screen reader hears it with the input. */
  describedBy?: string
}) {
  const errorId = useId()
  return (
    <div className="grid gap-1">
      <Input
        id={id}
        type="number"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={[error ? errorId : null, describedBy].filter(Boolean).join(' ') || undefined}
        onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
      />
      {error && (
        <p id={errorId} role="alert" className="text-body-sm text-destructive">{error}</p>
      )}
    </div>
  )
}

const SCOPE_TYPE_LABELS: Record<string, string> = {
  project_total: 'Project total',
  event_type: 'Event type',
  event: 'Event',
  metric: 'Metric',
}

/**
 * The undo surface for the false-positive ratchet.
 *
 * Marking an alert a false positive permanently tightens the scope it fired on
 * — it never decays and there is no confirmation step — so the only way back is
 * to see the override here and remove it. Deleting drops that scope straight
 * back to the project settings above; every other scope is untouched.
 */
function useScopeOverrides(slug: string) {
  return useQuery({
    queryKey: anomalyScopeOverridesKey(slug),
    queryFn: () => anomalySettingsApi.listScopeOverrides(slug),
    // Rendered as an ErrorState in the card.
    meta: SILENT_ERROR_META,
  })
}

function ScopeOverridesCard({ slug, canWrite }: { slug: string; canWrite: boolean }) {
  const qc = useQueryClient()
  const { confirm, dialog } = useConfirm()
  const { data, isPending, isError, error, refetch } = useScopeOverrides(slug)

  const removeMut = useMutation({
    // Its error is rendered under the list.
    meta: SILENT_ERROR_META,
    mutationFn: (overrideId: string) => anomalySettingsApi.deleteScopeOverride(slug, overrideId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: anomalyScopeOverridesKey(slug) })
    },
  })

  const overrides = data?.items ?? []

  // Removing an override is not undoable from here either: the scope drops
  // straight back to the project settings, and only more false-positive marks
  // would tighten it again. One click used to do it.
  const handleRemove = async (overrideId: string, scopeName: string) => {
    const ok = await confirm({
      title: 'Remove scope override',
      message: `Remove the override for "${scopeName}"? The scope goes back to the project settings above, and its false-positive count is lost.`,
      confirmLabel: 'Remove',
      variant: 'danger',
    })
    if (ok) removeMut.mutate(overrideId)
  }

  return (
    // A titled section, not a <Label> posing as a heading: the field
    // labels were larger than it, so the hierarchy read upside down.
    <Panel
      title="Scope overrides"
      subtitle="Scopes a false-positive mark made stricter, permanently."
    >
      {dialog}
      <div className="space-y-4 p-4">
        <p className="text-body-sm text-fg-tertiary">
          A <strong>false positive</strong> mark makes the detector stricter on that scope alone. Each
          override replaces the project sigma threshold and min expected count for its scope;
          removing it puts the scope back on the project settings.
        </p>

        {/* A failed load is NOT an empty list. `data` is undefined either way, so
            reading the length alone told an operator "no scope has been
            tightened" — a claim about the ratchet — when the request never
            answered. ErrorState is what this app shows for a
            load that failed, and it carries the retry this card needs: it is the
            only undo the permanent ratchet has. */}
        {isPending ? (
          <SectionSkeleton variant="list" rows={2} label="Loading scope overrides…" />
        ) : isError && data === undefined ? (
          <ErrorState
            compact
            title="Couldn't load scope overrides"
            error={error}
            onRetry={() => {
              void refetch()
            }}
          />
        ) : overrides.length === 0 ? (
          <p className="text-body text-fg-tertiary">
            No scope has been tightened. Every scope uses the project settings above.
          </p>
        ) : (
          <ul className="divide-y rounded-lg border">
            {overrides.map(override => (
              <li
                key={override.id}
                className="flex items-center justify-between gap-4 p-3 text-body"
              >
                <div className="min-w-0">
                  <p className="font-medium truncate">{override.scope_name || override.scope_ref}</p>
                  <p className="text-body-sm text-fg-tertiary">
                    {SCOPE_TYPE_LABELS[override.scope_type] ?? override.scope_type}
                    {override.scan_config_name ? ` · ${override.scan_config_name}` : ''} · sigma{' '}
                    {override.sigma_threshold} · min expected {override.min_expected_count} ·{' '}
                    {countOf(override.false_positive_count, 'false positive', 'false positives')}
                  </p>
                </div>
                {canWrite && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={removeMut.isPending}
                    onClick={() => { void handleRemove(override.id, override.scope_name || override.scope_ref) }}
                    aria-label={`Remove override for ${override.scope_name || override.scope_ref}`}
                  >
                    Remove
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}

        {removeMut.isError && (
          <p className="text-body text-destructive">{getErrorMessage(removeMut.error)}</p>
        )}
      </div>
    </Panel>
  )
}

/**
 * One setting: its label, the input and ONE line of help; the longer
 * explanations sit in one "How detection works" disclosure. Each field used to
 * carry three to five lines of 12px text, so the page read as a wall of grey and paired
 * fields' help blocks misaligned their rows.
 */
function SettingField({
  id,
  label,
  hint,
  note,
  children,
}: {
  id: string
  label: string
  hint: ReactNode
  /** A fact about this field that lives elsewhere, e.g. scopes that override it. */
  note?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="grid content-start gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
      <p id={`${id}-hint`} className="m-0 text-caption text-fg-tertiary">{hint}</p>
      {note && <p className="m-0 text-caption text-fg-secondary">{note}</p>}
    </div>
  )
}

/** A titled group of fields inside the Detection section. */
function SettingGroup({ title, lead, children }: { title: string; lead: string; children: ReactNode }) {
  const headingId = useId()
  return (
    <section aria-labelledby={headingId} className="grid gap-3">
      <div>
        <h3 id={headingId} className="m-0 text-body-sm font-semibold">{title}</h3>
        <p className="m-0 text-caption text-fg-tertiary">{lead}</p>
      </div>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">{children}</div>
    </section>
  )
}

export function MonitoringTab({ slug }: { slug: string }) {
  const qc = useQueryClient()
  const canWrite = useCanWriteProject()
  const { confirm, dialog } = useConfirm()
  const settingsQuery = useQuery({
    queryKey: projectAnomalySettingsKey(slug),
    queryFn: () => anomalySettingsApi.get(slug),
    // Rendered as an ErrorState below, with a retry.
    meta: SILENT_ERROR_META,
  })
  const settings = settingsQuery.data
  const overrideCount = useScopeOverrides(slug).data?.items.length ?? 0

  // One save model for the page: the fields edit `edits`, Save writes the
  // difference in one request, and "Saved" says it landed. The master switch
  // saves at once (after its confirm) through the same mutation and indicator.
  const [edits, setEdits] = useState<Partial<DetectorDraft>>({})
  const [savedVisible, setSavedVisible] = useState(false)
  const savedTimer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(savedTimer.current), [])

  const updateMut = useMutation({
    // Its error is rendered under the card.
    meta: SILENT_ERROR_META,
    mutationFn: (data: Partial<ProjectAnomalySettings>) => anomalySettingsApi.update(slug, data),
    onSuccess: saved => {
      qc.setQueryData(projectAnomalySettingsKey(slug), saved)
      void qc.invalidateQueries({ queryKey: projectAnomalySettingsKey(slug) })
      setSavedVisible(true)
      window.clearTimeout(savedTimer.current)
      savedTimer.current = window.setTimeout(() => setSavedVisible(false), SAVED_HINT_MS)
    },
  })

  const baselineWindowId = useId()
  const minHistoryId = useId()
  const sigmaThresholdId = useId()
  const minExpectedCountId = useId()
  const recentSignalWindowId = useId()
  const settlingMinutesId = useId()

  // Turning detection off stops every new signal and every alert in the
  // project the moment the switch moves — further-reaching than a rule delete,
  // which is confirmed. Switching it back on needs no warning.
  const setDetectionEnabled = async (enabled: boolean) => {
    if (!enabled) {
      const ok = await confirm({
        title: 'Stop detecting anomalies in this project?',
        message: 'No new signals or alerts will be raised until detection is turned back on. Signals already raised stay on the Anomalies page.',
        confirmLabel: 'Turn off detection',
        variant: 'danger',
      })
      if (!ok) return
    }
    updateMut.mutate({ anomaly_detection_enabled: enabled })
  }

  const draft: DetectorDraft | null = settings ? { ...draftOf(settings), ...edits } : null
  const patch = draft && settings ? patchOf(draft, settings) : {}
  const dirty = Object.keys(patch).length > 0
  // `?dryRun=` changes only the query, so a preview never asks. Nor does a
  // branch switch: these settings belong to the project, so the draft stays.
  const unsaved = useUnsavedChangesGuard(canWrite && dirty, { ignorePageLeave: true })

  if (settingsQuery.isError && !settings) {
    // A failed load used to read "Loading detection settings…" forever.
    return (
      <ErrorState
        title="Couldn't load detection settings"
        error={settingsQuery.error}
        onRetry={() => { void settingsQuery.refetch() }}
      />
    )
  }

  if (!settings || !draft) {
    // The page's shape, not a sentence (#237).
    return <PageSkeleton variant="settings" label="Loading detection settings…" />
  }

  const invalid = hasErrors(draft, settings)

  const setNumber = (key: NumberKey, value: string) => {
    updateMut.reset()
    setEdits(previous => {
      const next = { ...previous, [key]: value }
      if (value === String(settings[key])) delete next[key]
      return next
    })
  }
  const setScope = (key: ScopeKey, value: boolean) => {
    updateMut.reset()
    setEdits(previous => {
      const next = { ...previous, [key]: value }
      if (value === settings[key]) delete next[key]
      return next
    })
  }
  const save = async () => {
    try {
      await updateMut.mutateAsync(patch)
      // Clear only what was sent: a field typed while the request was in
      // flight is a new edit, not part of this save. The refetched value
      // drops an edit that now equals it.
      setEdits(previous => {
        const next = { ...previous }
        for (const key of Object.keys(patch) as (keyof DetectorDraft)[]) {
          if (next[key] === draft[key]) delete next[key]
        }
        return next
      })
    } catch {
      // The refusal is rendered under the card; the fields keep what was typed.
    }
  }

  // The settling allowance and the open signal window constrain each other: a
  // bucket held back past the window is already stale when it is finally scored,
  // so every signal on the project would read as closed on the Anomalies page
  // while alerts kept firing. The backend refuses that pair from both directions
  // (see settling_window_conflict); these bounds, which follow the drafted pair,
  // are the hint that keeps an operator from walking into the 422.
  const windowBounds = boundsOf('recent_signal_window_hours', draft, settings)
  const settlingBounds = boundsOf('anomaly_ingestion_settling_minutes', draft, settings)
  const settlingCeilingMinutes = settlingBounds.max ?? 1440
  const windowFloorHours = windowBounds.min

  // One line for the bucket pair. Deliberately says "the series being scored"
  // and not "the scan": these settings also govern catalog metrics, and a
  // MetricDefinition carries its own interval independent of any scan config —
  // so a daily metric under an hourly scan makes 14 buckets fourteen DAYS.
  const bucketNote = (
    <>
      A bucket is one collection interval of the series being scored. On an hourly
      scan, {settings.baseline_window_buckets} buckets of baseline is{' '}
      {settings.baseline_window_buckets} hours; on a daily catalog metric it is{' '}
      {settings.baseline_window_buckets} days.
    </>
  )

  // Overrides replace these two numbers per scope, so say so where they are set.
  const overrideNote =
    overrideCount > 0 ? (
      <button
        type="button"
        className="underline underline-offset-2"
        onClick={() => {
          const target = document.getElementById('scope-overrides')
          target?.scrollIntoView?.({ block: 'start' })
          target?.focus({ preventScroll: true })
        }}
      >
        {overrideCount === 1 ? '1 scope overrides' : `${overrideCount} scopes override`} this
      </button>
    ) : null

  const numberField = (key: NumberKey, id: string) => {
    const field = NUMBER_FIELDS.find(f => f.key === key)!
    const { min, max } = boundsOf(key, draft, settings)
    return (
      <NumberField
        id={id}
        min={min}
        max={max}
        step={field.step}
        value={draft[key]}
        error={fieldError(key, draft, settings)}
        onChange={value => setNumber(key, value)}
        describedBy={`${id}-hint`}
      />
    )
  }

  return (
    <PageContainer className="space-y-4">
      {dialog}
      {unsaved.dialog}
      {/* "Detection settings" — the same words as the buttons on the Anomalies
          and Alerting pages that lead here. Detection raises SIGNALS; alert
          rules are layered on top. The shared page header gives it a real h1. */}
      <PageHeader
        eyebrow="Quality"
        title="Detection settings"
        description="When tripl flags a spike or drop, across every scan in this project."
      />

      {!canWrite && <ReadOnlyNotice />}
      {/* Persistent while it is off, not only at the moment of the switch:
          the page otherwise looks configured and working. */}
      {!settings.anomaly_detection_enabled && (
        <p
          role="status"
          className="flex items-start gap-2 rounded-card border px-3 py-2.5 text-body-sm border-warning bg-warning-soft"
        >
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-warning" />
          {DETECTION_OFF_MESSAGE}
        </p>
      )}
      {settingsQuery.isError && (
        // A failed refresh after a save keeps the settings on screen
        // rather than replacing the whole tab.
        <p role="alert" className="text-body-sm text-destructive">
          Couldn't refresh detection settings: {getErrorMessage(settingsQuery.error)}
        </p>
      )}

      {canWrite ? (
        <Panel
          title="Detection"
          subtitle="Scans with a time column and a collection interval inherit these settings."
          right={
            <div className="flex items-center gap-3">
              <span className="min-w-16 text-right text-body-sm font-medium text-fg-tertiary">
                {settings.anomaly_detection_enabled ? 'Enabled' : 'Disabled'}
              </span>
              <Switch
                checked={settings.anomaly_detection_enabled}
                onCheckedChange={checked => { void setDetectionEnabled(checked) }}
                disabled={updateMut.isPending}
                aria-label="Toggle signal detection"
              />
            </div>
          }
        >
          <div className="space-y-6 p-4">
            {/* Four scopes, not three: catalog metrics have always been detected
                (detect_metrics defaults to on) but had no control here, so the
                only way to stop scoring them was to disable detection entirely.

                The legend and the sentence under it are the whole reason this is
                a fieldset: four checked boxes decide WHAT GETS SCORED AT ALL.
                `min-w-0` undoes the UA default `min-inline-size: min-content` on
                fieldset, which would stop the grid inside from ever shrinking. */}
            <fieldset className="min-w-0">
              <legend className="text-body-sm font-semibold">Score these scopes</legend>
              <p className="mt-0.5 mb-3 text-caption text-fg-tertiary">
                Detection scores only the scopes checked here. Unchecking one stops new signals
                being raised for it; signals already raised stay on the Anomalies page.
              </p>
              <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                {SCOPE_FIELDS.map(scope => (
                  <label key={scope.key} className="flex items-center gap-2 text-body">
                    <Checkbox
                      checked={draft[scope.key]}
                      onCheckedChange={checked => setScope(scope.key, !!checked)}
                    />
                    {scope.label}
                  </label>
                ))}
              </div>
            </fieldset>

            {/* Two groups: what counts as unusual, and when a bucket is
                judged. Sentence-case labels and `content-start` cells hold for
                every field. */}
            <SettingGroup
              title="Sensitivity"
              lead="What counts as unusual enough to raise a signal."
            >
              {/* The two settings that decide whether anything is flagged at all:
                  `_rolling_anomaly_at` skips a bucket whose
                  baseline expects fewer than min_expected_count, then flags it
                  only when |z| reaches the sigma threshold. */}
              <SettingField
                id={sigmaThresholdId}
                label="Sigma threshold"
                hint="Higher is quieter; lower catches smaller moves."
                note={overrideNote}
              >
                {numberField('sigma_threshold', sigmaThresholdId)}
              </SettingField>
              <SettingField
                id={minExpectedCountId}
                label="Min expected count"
                hint="Skip scopes too quiet to judge. 0 scores every bucket."
                note={overrideNote}
              >
                {numberField('min_expected_count', minExpectedCountId)}
              </SettingField>
            </SettingGroup>

            <SettingGroup
              title="Timing"
              lead="How much history a bucket is judged against, and when."
            >
              {/* Both counted in BUCKETS, and the labels say so: a bare "14" on
                  an hourly scan reads as fourteen days when it means fourteen
                  hours. */}
              <SettingField
                id={baselineWindowId}
                label="Baseline window (buckets)"
                hint="How many past buckets make the baseline."
              >
                {numberField('baseline_window_buckets', baselineWindowId)}
              </SettingField>
              <SettingField
                id={minHistoryId}
                label="Min history (buckets)"
                hint="Buckets a series needs before it is scored."
              >
                {numberField('min_history_buckets', minHistoryId)}
              </SettingField>
              <SettingField
                id={recentSignalWindowId}
                label="Open signal window (hours)"
                hint={`How long a signal stays open. ${windowFloorHours}–720 hours.`}
              >
                {numberField('recent_signal_window_hours', recentSignalWindowId)}
              </SettingField>
              <SettingField
                id={settlingMinutesId}
                label="Ingestion settling (minutes)"
                hint={`Wait for late rows before scoring. 0–${settlingCeilingMinutes} minutes.`}
              >
                {numberField('anomaly_ingestion_settling_minutes', settlingMinutesId)}
              </SettingField>
            </SettingGroup>

            {/* One disclosure for the page, not one per field: five "Learn
                more" toggles under five one-line hints read as a hint wall. */}
            <details className="text-caption text-fg-tertiary">
              <summary className="w-fit cursor-pointer select-none underline-offset-2 hover:underline">
                How detection works
              </summary>
              <dl className="mt-2 grid gap-2">
                <div>
                  <dt className="font-medium text-fg-secondary">Sigma threshold</dt>
                  <dd className="m-0">
                    How far a bucket has to sit from its baseline before it is flagged, counted in standard deviations of that baseline. Raise it for a quieter detector; lower it to catch smaller moves, at the cost of more signals.
                  </dd>
                </div>
                <div>
                  <dt className="font-medium text-fg-secondary">Min expected count</dt>
                  <dd className="m-0">
                    <>
                    A floor on the baseline, not on the bucket: any bucket whose baseline expects
                    fewer than {settings.min_expected_count} is skipped, so a quiet series cannot
                    raise a spike off a handful of events. 0 scores every bucket.
                  </>
                  </dd>
                </div>
                <div>
                  <dt className="font-medium text-fg-secondary">Baseline window and min history (buckets)</dt>
                  <dd className="m-0">
                    {bucketNote}
                  </dd>
                </div>
                <div>
                  <dt className="font-medium text-fg-secondary">Open signal window (hours)</dt>
                  <dd className="m-0">
                    <>
                    How long an anomaly keeps counting as an open signal on the Anomalies page
                    and in the sidebar badge. Alert delivery is unaffected. The floor is the
                    settling allowance beside it ({draft.anomaly_ingestion_settling_minutes} min):
                    a window that does not outlast the allowance would close every signal before
                    it could be scored.
                  </>
                  </dd>
                </div>
                <div>
                  <dt className="font-medium text-fg-secondary">Ingestion settling (minutes)</dt>
                  <dd className="m-0">
                    <>
                    How long a warehouse keeps delivering rows for a bucket after that bucket
                    closes. Those buckets are still collected and charted but raise no signal
                    until the allowance passes, so a half-delivered bucket is not read as a
                    drop — and the allowance is the detection latency you pay for that. The
                    ceiling is one minute under the open signal window beside it{' '}
                    ({draft.recent_signal_window_hours}h), and never above 1440 (24 hours).
                  </>
                  </dd>
                </div>
              </dl>
            </details>

            {updateMut.isError && (
              <p role="alert" className="text-body text-destructive">
                {getErrorMessage(updateMut.error)}
              </p>
            )}

            <div className="flex flex-wrap items-center gap-3 border-t pt-4">
              <Button disabled={!dirty || invalid || updateMut.isPending} onClick={() => { void save() }}>
                Save
              </Button>
              <Button
                variant="outline"
                disabled={!dirty || updateMut.isPending}
                onClick={() => {
                  updateMut.reset()
                  setEdits({})
                }}
              >
                Discard
              </Button>
              <span role="status" className="text-body-sm text-fg-tertiary">
                {updateMut.isPending
                  ? 'Saving…'
                  : dirty
                    ? 'Unsaved changes'
                    : savedVisible
                      ? 'Saved'
                      : ''}
              </span>
              <span className="text-caption text-fg-tertiary">
                Changes apply from the next metrics collection.
              </span>
            </div>
          </div>
        </Panel>
      ) : (
        // A viewer reads the settings; a disabled form kept live borders and
        // editing hints on controls that did nothing (#237 rule 4).
        <Panel title="Detection" subtitle="Scans with a time column and a collection interval inherit these settings.">
          <div className="p-4">
            <ReadOnlyDefinition
              items={[
                { label: 'Detection', value: settings.anomaly_detection_enabled ? 'Enabled' : 'Disabled' },
                {
                  label: 'Scored scopes',
                  value: SCOPE_FIELDS.filter(scope => settings[scope.key]).map(scope => scope.label).join(', ') || 'None',
                },
                { label: 'Sigma threshold', value: String(settings.sigma_threshold) },
                { label: 'Min expected count', value: String(settings.min_expected_count) },
                { label: 'Baseline window', value: `${settings.baseline_window_buckets} buckets` },
                { label: 'Min history', value: `${settings.min_history_buckets} buckets` },
                { label: 'Open signal window', value: `${settings.recent_signal_window_hours} hours` },
                { label: 'Ingestion settling', value: `${settings.anomaly_ingestion_settling_minutes} minutes` },
              ]}
            />
          </div>
        </Panel>
      )}

      {canWrite && settings.anomaly_detection_enabled && (
        <DetectorDryRunPanel slug={slug} settings={settings} draft={draft} />
      )}
      {canWrite && !settings.anomaly_detection_enabled && (
        <p className="text-body-sm text-fg-tertiary">
          Turn anomaly detection on to preview the impact of detector settings.
        </p>
      )}

      <div id="scope-overrides" tabIndex={-1} className="scroll-mt-4 outline-none">
        <ScopeOverridesCard slug={slug} canWrite={canWrite} />
      </div>

      <HolidayCalendarPanel slug={slug} country={settings.holiday_country ?? null} canWrite={canWrite} />
    </PageContainer>
  )
}
