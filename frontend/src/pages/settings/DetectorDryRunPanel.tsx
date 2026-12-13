import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { TriangleAlert } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'

import { anomalySettingsApi } from '@/api/anomalySettings'
import { ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { NativeSelect, Panel } from '@/components/settings/kit'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { anomalyDryRunKey, projectAnomalySettingsKey } from '@/lib/queryKeys'
import {
  appearingVerdictText,
  disappearingVerdictText,
  DRY_RUN_CAVEAT,
  DRY_RUN_SAVING_NOTE,
  DRY_RUN_STALE_MESSAGE,
  dryRunHeadline,
  historyShortText,
  isFinalStatus,
  losesRealIssue,
  partialText,
  progressText,
  queueText,
  scopeTypeLabel,
} from '@/lib/dryRunSummary'
import { getErrorMessage } from '@/lib/utils'
import type {
  AnomalySettingsDraft,
  AnomalySettingsDryRunJob,
  ProjectAnomalySettings,
} from '@/types'

import { DryRunSignalList } from './DryRunSignalList'

const DRY_RUN_PARAM = 'dryRun'
const POLL_MS = 2000

type Weeks = 1 | 2 | 4
const WEEK_CHOICES: readonly Weeks[] = [1, 2, 4]

const NUMBER_KNOBS = [
  { key: 'sigma_threshold', label: 'Sigma threshold', min: 0.1, step: '0.1' },
  { key: 'min_expected_count', label: 'Min expected count', min: 0, step: '1' },
  { key: 'baseline_window_buckets', label: 'Baseline window (buckets)', min: 1, step: '1' },
  { key: 'min_history_buckets', label: 'Min history (buckets)', min: 1, step: '1' },
] as const

const SCOPE_KNOBS = [
  { key: 'detect_project_total', label: 'Project total' },
  { key: 'detect_event_types', label: 'Event types' },
  { key: 'detect_events', label: 'Events' },
  { key: 'detect_metrics', label: 'Metrics' },
] as const

type NumberKey = (typeof NUMBER_KNOBS)[number]['key']
type ScopeKey = (typeof SCOPE_KNOBS)[number]['key']
type SavedKnobs = Pick<ProjectAnomalySettings, NumberKey | ScopeKey>

/** The draft: numbers stay text while typed so an empty field is not read as 0. */
type Draft = Record<NumberKey, string> & Record<ScopeKey, boolean>

function draftOf(settings: SavedKnobs): Draft {
  return {
    sigma_threshold: String(settings.sigma_threshold),
    min_expected_count: String(settings.min_expected_count),
    baseline_window_buckets: String(settings.baseline_window_buckets),
    min_history_buckets: String(settings.min_history_buckets),
    detect_project_total: settings.detect_project_total,
    detect_event_types: settings.detect_event_types,
    detect_events: settings.detect_events,
    detect_metrics: settings.detect_metrics,
  }
}

/** The knobs that differ from the saved settings; null while a number is unusable. */
function changesOf(draft: Draft, saved: SavedKnobs): AnomalySettingsDraft | null {
  const changes: Record<string, number | boolean> = {}
  for (const knob of NUMBER_KNOBS) {
    const text = draft[knob.key].trim()
    const value = Number(text)
    if (text === '' || !Number.isFinite(value) || value < knob.min) return null
    if (value !== saved[knob.key]) changes[knob.key] = value
  }
  for (const knob of SCOPE_KNOBS) {
    if (draft[knob.key] !== saved[knob.key]) changes[knob.key] = draft[knob.key]
  }
  return changes as AnomalySettingsDraft
}

function conflictJobId(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null
  const detail = error.detail
  if (detail && typeof detail === 'object' && 'job_id' in detail) {
    const id = (detail as { job_id: unknown }).job_id
    return typeof id === 'string' ? id : null
  }
  return null
}

function Banner({ children }: { children: React.ReactNode }) {
  return (
    <p
      role="status"
      className="flex items-start gap-2 rounded-card border px-3 py-2.5 text-body-sm border-warning bg-warning-soft"
    >
      <TriangleAlert aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-warning" />
      <span>{children}</span>
    </p>
  )
}

function DryRunResult({ slug, job }: { slug: string; job: AnomalySettingsDryRunJob }) {
  const [tab, setTab] = useState<'disappeared' | 'appeared'>('disappeared')
  const summary = job.result_summary
  if (!summary) return null
  const partial = partialText(summary)
  const historyShort = historyShortText(summary, {
    saved: job.saved_settings,
    draft: job.draft_settings,
  })
  const scopeTypes = Object.entries(summary.by_scope_type)
  const lostReal = losesRealIssue(summary)
  const disappeared = summary.verdicts.disappeared
  const appeared = summary.verdicts.appeared

  return (
    <div className="space-y-3">
      {job.stale && <Banner>{DRY_RUN_STALE_MESSAGE}</Banner>}
      {partial && <Banner>{partial}</Banner>}
      {historyShort && <Banner>{historyShort}</Banner>}

      <p className="text-body font-semibold">{dryRunHeadline(summary)}</p>
      <p className="text-caption text-fg-tertiary">{DRY_RUN_CAVEAT}</p>

      {scopeTypes.length > 0 && (
        <table className="w-full text-body-sm">
          <thead>
            <tr className="text-left text-fg-tertiary">
              <th className="py-1 font-medium">Scope type</th>
              <th className="py-1 font-medium">Saved</th>
              <th className="py-1 font-medium">Draft</th>
              <th className="py-1 font-medium">Disappear</th>
              <th className="py-1 font-medium">Appear</th>
            </tr>
          </thead>
          <tbody>
            {scopeTypes.map(([type, counts]) => (
              <tr key={type} className="border-t">
                <td className="py-1">{scopeTypeLabel(type)}</td>
                <td className="py-1 tabular-nums">{counts.saved}</td>
                <td className="py-1 tabular-nums">{counts.draft}</td>
                <td className="py-1 tabular-nums">{counts.disappeared}</td>
                <td className="py-1 tabular-nums">{counts.appeared}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {summary.planned.saved + summary.planned.draft > 0 && (
        <p className="text-caption text-fg-tertiary">
          Signals inside planned events are counted apart: {summary.planned.saved} saved,{' '}
          {summary.planned.draft} draft.
        </p>
      )}
      <p className="text-caption text-fg-tertiary">
        For reference, {summary.stored_signals_reference} signals are stored for this period.
      </p>
      {summary.signals_truncated > 0 && (
        <p className="text-caption text-fg-tertiary">
          The lists below hold the first part of the differences; {summary.signals_truncated} more
          are counted above but not listed.
        </p>
      )}

      {disappeared && (
        <p
          data-testid="disappearing-verdicts"
          className={lostReal ? 'text-body-sm font-medium text-destructive' : 'text-body-sm'}
        >
          {disappearingVerdictText(disappeared)}
          {lostReal && ' A signal someone marked a real issue would be lost.'}
        </p>
      )}
      {appeared && <p className="text-body-sm">{appearingVerdictText(appeared)}</p>}

      <div role="tablist" aria-label="Signals that differ" className="flex gap-2">
        {(['disappeared', 'appeared'] as const).map(change => (
          <Button
            key={change}
            role="tab"
            aria-selected={tab === change}
            variant={tab === change ? 'secondary' : 'ghost'}
            size="sm"
            onClick={() => setTab(change)}
          >
            {change === 'disappeared'
              ? `Disappeared (${summary.disappeared + summary.planned.disappeared})`
              : `Appeared (${summary.appeared + summary.planned.appeared})`}
          </Button>
        ))}
      </div>
      <DryRunSignalList key={tab} slug={slug} jobId={job.id} change={tab} />
      <p className="text-caption text-fg-tertiary">{DRY_RUN_SAVING_NOTE}</p>
    </div>
  )
}

/**
 * "Preview impact": score the last weeks under the saved and under a draft of
 * the detector settings and list the signals that differ. Nothing is saved,
 * written to detection tables or sent; the run is a background job, found again
 * after a reload through the `?dryRun=` URL parameter.
 */
export function DetectorDryRunPanel({
  slug,
  settings,
  onSave,
}: {
  slug: string
  settings: ProjectAnomalySettings
  onSave: (data: Partial<ProjectAnomalySettings>) => Promise<unknown>
}) {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const jobId = params.get(DRY_RUN_PARAM)

  const savedKey = JSON.stringify(draftOf(settings))
  const [draft, setDraft] = useState<Draft>(() => draftOf(settings))
  const [touched, setTouched] = useState(false)
  const [seededFrom, setSeededFrom] = useState(savedKey)
  // Adjust while rendering: an untouched draft follows the saved settings.
  if (seededFrom !== savedKey) {
    setSeededFrom(savedKey)
    if (!touched) setDraft(draftOf(settings))
  }

  const [weeks, setWeeks] = useState<Weeks>(2)
  const [ignoreOverrides, setIgnoreOverrides] = useState(false)

  const setJobId = (id: string | null) => {
    setParams(
      previous => {
        const next = new URLSearchParams(previous)
        if (id) next.set(DRY_RUN_PARAM, id)
        else next.delete(DRY_RUN_PARAM)
        return next
      },
      { replace: true },
    )
  }

  const jobQuery = useQuery({
    queryKey: anomalyDryRunKey(slug, jobId),
    queryFn: () => anomalySettingsApi.getDryRun(slug, jobId as string),
    enabled: !!jobId,
    meta: SILENT_ERROR_META,
    refetchInterval: query => {
      const status = query.state.data?.status
      return status === 'pending' || status === 'running' ? POLL_MS : false
    },
  })
  const job = jobQuery.data

  const changes = changesOf(draft, settings)
  // Saving writes the draft on screen, so only what the shown run scored may be saved.
  const shownDraft = job && job.result_summary ? JSON.stringify(draftOf(job.draft_settings)) : null
  const unpreviewed = shownDraft !== null && shownDraft !== JSON.stringify(draft)
  const active = !!job && !isFinalStatus(job.status)
  const canPreview = changes !== null && (Object.keys(changes).length > 0 || ignoreOverrides) && !active

  const startMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () =>
      anomalySettingsApi.startDryRun(slug, {
        draft: changes ?? {},
        weeks,
        ignore_overrides: ignoreOverrides,
      }),
    onSuccess: started => {
      qc.setQueryData(anomalyDryRunKey(slug, started.id), started)
      setJobId(started.id)
    },
    onError: error => {
      const existing = conflictJobId(error)
      if (existing) {
        void qc.invalidateQueries({ queryKey: anomalyDryRunKey(slug, existing) })
        setJobId(existing)
      }
    },
  })

  const cancelMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => anomalySettingsApi.cancelDryRun(slug, jobId as string),
    onSuccess: cancelled => {
      qc.setQueryData(anomalyDryRunKey(slug, cancelled.id), cancelled)
    },
  })

  const saveMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (data: Partial<ProjectAnomalySettings>) => onSave(data),
    onSuccess: () => {
      setTouched(false)
      void qc.invalidateQueries({ queryKey: projectAnomalySettingsKey(slug) })
      if (jobId) void qc.invalidateQueries({ queryKey: anomalyDryRunKey(slug, jobId) })
    },
  })

  const setNumber = (key: NumberKey, value: string) => {
    setTouched(true)
    setDraft(previous => ({ ...previous, [key]: value }))
  }
  const setScope = (key: ScopeKey, value: boolean) => {
    setTouched(true)
    setDraft(previous => ({ ...previous, [key]: value }))
  }

  const conflict = startMut.isError ? conflictJobId(startMut.error) : null
  const startError = startMut.isError && !conflict ? getErrorMessage(startMut.error) : null
  const pendingText = job ? queueText(job) : null

  return (
    <Panel
      title="Preview impact"
      subtitle="Try different detector settings on the last few weeks before you save them."
    >
      <div className="space-y-4 p-4">
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          {NUMBER_KNOBS.map(knob => (
            <label key={knob.key} className="space-y-1 text-body-sm">
              <span>Try {knob.label.charAt(0).toLowerCase() + knob.label.slice(1)}</span>
              <Input
                type="number"
                min={knob.min}
                step={knob.step}
                value={draft[knob.key]}
                onChange={event => setNumber(knob.key, event.target.value)}
              />
            </label>
          ))}
        </div>
        <fieldset className="min-w-0">
          <legend className="text-body-sm font-semibold">Scopes in the preview</legend>
          <div className="mt-2 grid grid-cols-2 gap-3 md:grid-cols-4">
            {SCOPE_KNOBS.map(scope => (
              <label key={scope.key} className="flex items-center gap-2 text-body">
                <Checkbox
                  checked={draft[scope.key]}
                  onCheckedChange={checked => setScope(scope.key, !!checked)}
                                  />
                Try {scope.label}
              </label>
            ))}
          </div>
        </fieldset>

        <div className="flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-2 text-body-sm">
            <span aria-hidden="true">Period</span>
            <NativeSelect
              aria-label="Period"
              size="sm"
              value={String(weeks)}
              onChange={value => setWeeks(Number(value) as Weeks)}
              options={WEEK_CHOICES.map(choice => ({
                value: String(choice),
                label: choice === 1 ? 'Last week' : `Last ${choice} weeks`,
              }))}
            />
          </div>
          <label className="flex items-center gap-2 text-body-sm">
            <Switch
              checked={ignoreOverrides}
              onCheckedChange={setIgnoreOverrides}
              aria-label="Ignore per-scope overrides"
            />
            Ignore per-scope overrides
          </label>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            disabled={!canPreview || startMut.isPending}
            onClick={() => startMut.mutate()}
          >
            Preview impact
          </Button>
          <Button
            variant="outline"
            disabled={
              !changes || Object.keys(changes).length === 0 || saveMut.isPending || unpreviewed
            }
            onClick={() => { if (changes) saveMut.mutate(changes as Partial<ProjectAnomalySettings>) }}
          >
            Save these settings
          </Button>
        </div>
        {unpreviewed && (
          <p className="text-caption text-fg-tertiary">
            The fields changed since this preview. Preview again to save them.
          </p>
        )}
        {saveMut.isError && (
          <p role="alert" className="text-body-sm text-destructive">
            {getErrorMessage(saveMut.error)}
          </p>
        )}
        {startError && (
          <p role="alert" className="text-body-sm text-destructive">{startError}</p>
        )}
        {conflict && (
          <p role="status" className="text-body-sm text-fg-tertiary">
            A preview is already running for this project; showing it.
          </p>
        )}

        {jobId && jobQuery.isError && (
          <p role="alert" className="text-body-sm text-destructive">
            Couldn&apos;t load the preview: {getErrorMessage(jobQuery.error)}
          </p>
        )}

        {job && (job.status === 'pending' || job.status === 'running') && (
          <div className="space-y-2" role="status">
            {pendingText ? (
              <p className="text-body-sm">{pendingText}</p>
            ) : (
              <>
                <p className="text-body-sm">{progressText(job)}</p>
                <progress
                  className="h-2 w-full"
                  max={Math.max(job.scopes_total, 1)}
                  value={job.scopes_done}
                  aria-label="Preview progress"
                />
              </>
            )}
            <Button
              variant="outline"
              size="sm"
              disabled={cancelMut.isPending || job.cancel_requested}
              onClick={() => cancelMut.mutate()}
            >
              {job.cancel_requested ? 'Cancelling…' : 'Cancel'}
            </Button>
          </div>
        )}

        {job?.status === 'failed' && (
          <p role="alert" className="text-body-sm text-destructive">
            The preview failed{job.error_message ? `: ${job.error_message}` : '.'}
          </p>
        )}
        {job?.status === 'cancelled' && !job.result_summary && (
          <p className="text-body-sm text-fg-tertiary">The preview was cancelled.</p>
        )}
        {job && isFinalStatus(job.status) && job.status !== 'failed' && (
          <DryRunResult slug={slug} job={job} />
        )}
        {!job && (
          <p className="text-caption text-fg-tertiary">{DRY_RUN_CAVEAT}</p>
        )}
      </div>
    </Panel>
  )
}
