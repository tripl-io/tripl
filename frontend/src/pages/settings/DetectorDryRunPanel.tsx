import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { TriangleAlert } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'

import { anomalySettingsApi } from '@/api/anomalySettings'
import { ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { NativeSelect, Panel } from '@/components/settings/kit'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { anomalyDryRunKey } from '@/lib/queryKeys'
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
import type { AnomalySettingsDryRunJob, ProjectAnomalySettings } from '@/types'

import { type DetectorDraft, previewChangesOf, previewKey, previewKeyOf } from './detectorDraft'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DryRunSignalList } from './DryRunSignalList'

const DRY_RUN_PARAM = 'dryRun'
const POLL_MS = 2000

type Weeks = 1 | 2 | 4
const WEEK_CHOICES: readonly Weeks[] = [1, 2, 4]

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

      <Tabs value={tab} onValueChange={value => setTab(value as typeof tab)}>
        <TabsList variant="segmented" size="sm" aria-label="Signals that differ">
          <TabsTrigger value="disappeared">
            {`Disappeared (${summary.disappeared + summary.planned.disappeared})`}
          </TabsTrigger>
          <TabsTrigger value="appeared">
            {`Appeared (${summary.appeared + summary.planned.appeared})`}
          </TabsTrigger>
        </TabsList>
        {(['disappeared', 'appeared'] as const).map(change => (
          <TabsContent key={change} value={change}>
            <DryRunSignalList slug={slug} jobId={job.id} change={change} />
          </TabsContent>
        ))}
      </Tabs>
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
  draft,
}: {
  slug: string
  settings: ProjectAnomalySettings
  /** The Detection card's fields as drafted: the preview scores these, unsaved. */
  draft: DetectorDraft
}) {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const jobId = params.get(DRY_RUN_PARAM)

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

  const changes = previewChangesOf(draft, settings)
  // A shown result scored an earlier draft; say so once the fields moved on.
  const staleResult =
    !!job && !!job.result_summary && previewKeyOf(job.draft_settings) !== previewKey(draft)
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

  const conflict = startMut.isError ? conflictJobId(startMut.error) : null
  const startError = startMut.isError && !conflict ? getErrorMessage(startMut.error) : null
  const pendingText = job ? queueText(job) : null

  return (
    <Panel
      title="Preview impact"
      subtitle="Score the last few weeks with the settings above, saved or not, and list the signals that would change."
    >
      <div className="space-y-4 p-4">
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
            <Checkbox
              checked={ignoreOverrides}
              onCheckedChange={(v) => setIgnoreOverrides(v === true)}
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
        </div>
        {changes === null && (
          <p className="text-caption text-fg-tertiary">
            Preview is off while a setting above is not a valid number. Fix the one marked in red.
          </p>
        )}
        {changes !== null && Object.keys(changes).length === 0 && !ignoreOverrides && !job && (
          <p className="text-caption text-fg-tertiary">
            Change a setting above to preview its impact; nothing is saved by previewing.
          </p>
        )}
        {staleResult && (
          <p className="text-caption text-fg-tertiary">
            The settings above changed since this preview. Preview again to refresh it.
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
