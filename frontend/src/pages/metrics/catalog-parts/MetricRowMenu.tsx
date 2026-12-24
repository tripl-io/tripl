import { useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Archive,
  ArchiveRestore,
  CheckCircle2,
  Copy,
  MoreVertical,
  Pencil,
  RefreshCw,
} from 'lucide-react'
import { toast } from 'sonner'
import { ApiError } from '@/api/client'
import { metricsCatalogApi } from '@/api/metricsCatalog'
import { createWithCopiedOwner } from '@/lib/createWithCopiedOwner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import {
  startMetricCollectionWatch,
  useIsMetricCollectionWatched,
} from '@/hooks/useMetricCollectionWatcher'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { getErrorMessage } from '@/lib/utils'
import type { MetricDefinitionListItem, MetricStatus } from '@/types'
import { copyName } from '../copyName'
import {
  ARCHIVE_TOAST_MS,
  MAX_COPY_NAME_ATTEMPTS,
  buildDuplicatePayload,
  catalogKeys,
  invalidateCatalog,
} from './metricsCatalogHelpers'

interface MetricRowMenuProps {
  metric: MetricDefinitionListItem
  slug: string
  existingNames: ReadonlySet<string>
  isCoachTarget: boolean
}

/**
 * Per-row overflow (kebab) menu: Edit, Duplicate as draft, Collect now, and
 * Archive/Restore. Reuses the shared Radix DropdownMenu primitive (same one the
 * monitoring detail page uses). The trigger stops click propagation so opening
 * the menu never fires the row's navigate-on-click (mirrors the reorder handle /
 * checkbox); the menu content is portaled, so item clicks never bubble to the
 * row either.
 */
export function MetricRowMenu({ metric, slug, existingNames, isCoachTarget }: MetricRowMenuProps) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { notifyMetricCollectStarted } = useDemoScenarioActions()
  const isArchived = metric.status === 'archived'
  const duplicateMut = useMutation({
    mutationFn: async () => {
      const def = await metricsCatalogApi.get(slug, metric.id)
      // The loaded list is only the filtered view, so a hidden `<name>_copy`
      // can still be taken: on a name clash take the next suffix rather than
      // failing the whole action.
      const taken = new Set(existingNames)
      for (let attempt = 1; ; attempt += 1) {
        const name = copyName(def.name, taken)
        try {
          const payload = buildDuplicatePayload(def, `${def.display_name} (copy)`, name)
          return await createWithCopiedOwner(
            body => metricsCatalogApi.create(slug, body),
            payload,
            payload.owner_id,
          )
        } catch (error) {
          const nameTaken = error instanceof ApiError && error.status === 409
          if (!nameTaken || attempt >= MAX_COPY_NAME_ATTEMPTS) throw error
          taken.add(name)
        }
      }
    },
    onSuccess: ({ created, ownerDropped }) => {
      invalidateCatalog(qc, slug)
      toast.success(
        ownerDropped
          ? 'Metric duplicated as a draft. The owner is not copied: they are no longer a member of this project.'
          : 'Metric duplicated as a draft.',
      )
      navigate(projectPath(currentOrgSlug(), slug, `/metrics/${created.id}/edit`))
    },
    // No onError: the global backstop already toasts this exact message.
  })

  const statusMut = useMutation({
    mutationFn: (status: MetricStatus) => metricsCatalogApi.update(slug, metric.id, { status }),
    onSuccess: (_data, status) => {
      invalidateCatalog(qc, slug)
      // Archiving stops collection; the toast carries the way back,
      // names the metric and stays long enough to be read: a misclicked
      // Archive went unnoticed behind the default ~4s toast.
      const previousStatus = metric.status
      const name = `“${metric.display_name}”`
      toast.success(
        status === 'archived' ? `${name} archived — collection stopped.` : `${name} restored.`,
        {
          duration: ARCHIVE_TOAST_MS,
          action: {
            label: 'Undo',
            onClick: () => {
              metricsCatalogApi.update(slug, metric.id, { status: previousStatus }).then(
                () => invalidateCatalog(qc, slug),
                (error: unknown) => toast.error(`Could not undo — ${getErrorMessage(error)}`),
              )
            },
          },
        },
      )
    },
  })

  // The review state metrics carry but no screen could set.
  const reviewMut = useMutation({
    mutationFn: (reviewed: boolean) => metricsCatalogApi.update(slug, metric.id, { reviewed }),
    onSuccess: (_data, reviewed) => {
      invalidateCatalog(qc, slug)
      toast.success(
        reviewed
          ? `“${metric.display_name}” marked reviewed.`
          : `“${metric.display_name}” marked not reviewed.`,
      )
    },
  })

  // The watch is detached from this row: search, a filter, a stat toggle or
  // leaving the page all unmount the row, and each used to end the watch
  // silently, breaking the "you will be notified" promise. The list is
  // refreshed on success AND on error, so the row's status never stays stale.
  const isCollecting = useIsMetricCollectionWatched(slug, metric.id)
  const collectMut = useMutation({
    meta: SILENT_ERROR_META,
    // The organization and its cache keys are read when Collect is pressed and
    // travel with the run: by the time it is accepted, or finished, the user may
    // have switched to another organization, where the same slug is another project.
    mutationFn: (_origin: { org: string | null; keys: ReturnType<typeof catalogKeys> }) =>
      metricsCatalogApi.collect(slug, metric.id),
    onSuccess: (_data, { org, keys }) => {
      toast.success('Collection started — you will be notified when it finishes.')
      // The slug travels with the watch: leaving the project mid-run must not
      // repoint the poll at another project's metric id.
      startMetricCollectionWatch(
        { org, slug, metricId: metric.id, displayName: metric.display_name },
        { onSettled: () => invalidateCatalog(qc, slug, keys) },
      )
      // Only a collect the USER started advances the scenario — the demo's tick
      // manufactures collections of its own. Inert elsewhere.
      notifyMetricCollectStarted(metric.id)
    },
    // Its own toast (silenced in the backstop): what failed, and why.
    onError: error => toast.error(`Could not start collection — ${getErrorMessage(error)}`),
  })

  const busy =
    duplicateMut.isPending
    || statusMut.isPending
    || reviewMut.isPending
    || collectMut.isPending
    || isCollecting

  return (
    <DropdownMenu>
      {/* One row carries the collect mark, so the coaching reads as an example
          rather than a per-row instruction. Anchoring the trigger (not the menu)
          keeps the mark visible while the menu is still closed. */}
      <ScenarioCoachMark step="live-loop/collect-metric" when={isCoachTarget} busy={collectMut.isPending}>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            aria-label={`Actions for ${metric.display_name}`}
            className="flex items-center justify-center rounded-sm p-0.5 hover:bg-[var(--surface-hover)] text-fg-tertiary"
            onClick={event => event.stopPropagation()}
          >
            <MoreVertical className="h-3.5 w-3.5" />
          </button>
        </DropdownMenuTrigger>
      </ScenarioCoachMark>
      {/* The portaled content still bubbles clicks through the REACT tree (portal
          synthetic events), so without this stop the row's navigate-on-click fires
          for every item selection and unmounts the row mid-action. */}
      <DropdownMenuContent
        align="end"
        sideOffset={6}
        className="w-[184px]"
        onClick={event => event.stopPropagation()}
      >
        <DropdownMenuItem
          className="text-body-sm"
          onSelect={() => navigate(projectPath(currentOrgSlug(), slug, `/metrics/${metric.id}/edit`))}
        >
          <Pencil className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" /> Edit
        </DropdownMenuItem>
        <DropdownMenuItem
          className="text-body-sm"
          disabled={busy}
          onSelect={() => duplicateMut.mutate()}
        >
          <Copy className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" /> Duplicate as draft
        </DropdownMenuItem>
        {/* The collect step's second gesture, once its menu is open. */}
        <ScenarioCoachMark
          step="live-loop/collect-metric"
          followUp
          when={isCoachTarget}
          tag="Then click here"
          side="left"
        >
          <DropdownMenuItem
            className="text-body-sm"
            disabled={busy}
            onSelect={() => collectMut.mutate({ org: currentOrgSlug(), keys: catalogKeys(slug) })}
          >
            <RefreshCw className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" /> Collect now
          </DropdownMenuItem>
        </ScenarioCoachMark>
        <DropdownMenuItem
          className="text-body-sm"
          disabled={busy}
          onSelect={() => reviewMut.mutate(!metric.reviewed)}
        >
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" />{' '}
          {metric.reviewed ? 'Mark not reviewed' : 'Mark reviewed'}
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          className="text-body-sm"
          variant={isArchived ? 'default' : 'destructive'}
          disabled={busy}
          onSelect={() => statusMut.mutate(isArchived ? 'active' : 'archived')}
        >
          {isArchived ? (
            <>
              <ArchiveRestore className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" /> Restore
            </>
          ) : (
            <>
              <Archive className="h-3.5 w-3.5 shrink-0" /> Archive
            </>
          )}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
