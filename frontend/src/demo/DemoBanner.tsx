/**
 * Persistent demo banner.
 *
 * Shown across every surface of a demo project (mounted in the app Layout). It
 * makes the project's synthetic/local nature unmistakable, shows how fresh the
 * data is (an outdated demo's warning names the demo data version it was built
 * from), and exposes Reset / Delete behind a "Manage
 * demo" menu — both confirmed, both scoped to the demo endpoints, both offered
 * only to the demo's creator or an organization owner or admin. On delete it returns to the
 * Projects list.
 *
 * It also owns the one way back into the guided onboarding: being
 * mounted on every demo surface, its "Tour & chapters" opens the tour, and the
 * tour offers the dismissed welcome panel back. For the same reason
 * it hosts the tour's docked card, which follows the reader from surface to
 * surface (#251).
 *
 * One row, not a stack: the banner and the scenario strip used to be
 * two blocks above every page title, ~170 px on a desktop and ~250 px on a
 * phone. The strip now arrives as the `scenario` slot and sits in the middle of
 * the banner's own row — about 44 px, on one line from `lg` up, where the
 * actions give up their visible labels while a scenario shares the row (their
 * names stay). Below `lg` the whole bar folds into a pill that opens it.
 */

import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Compass, FlaskConical, Info, MoreHorizontal, RotateCcw, Trash2 } from 'lucide-react'
import { ApiError } from '@/api/client'
import { projectsApi } from '@/api/projects'
import { clearProtectedQueries, useAuth } from '@/components/auth-context'
import { DisclosureChevron } from '@/components/primitives/disclosure-chevron'
import { InlineAlert } from '@/components/primitives/inline-alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useBranchContext } from '@/hooks/useBranch'
import { useConfirm } from '@/hooks/useConfirm'
import { formatRelativeTime } from '@/lib/datetime'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { canManageProject } from '@/lib/permissions'
import { keySegment, projectKey, projectsKey } from '@/lib/queryKeys'
import { cn, getErrorMessage } from '@/lib/utils'
import type { Project } from '@/types'
import { ProductTour } from './ProductTour'
import { setTourOpen, useTourOpen } from './tourOpen'
import { ProvisioningPhaseList } from './ProvisioningPhaseList'
import { DemoDataBadge } from './capabilityBadges'
import { useDemoScenarioActions } from './demoScenarioContext'
import { forgetDemoLocalState, forgetDemoGuidance, forgetStoredDemoBranch } from './demoLocalState'
import { CURRENT_DEMO_RECIPE_VERSION, isOutdatedDemoRecipe } from './demoRecipe'
import {
  DEMO_PROVISION_ESTIMATE,
  DEMO_PROVISION_TIMEOUT_LABEL,
  DEMO_PROVISION_TIMEOUT_MS,
  provisioningProgressOf,
  type ProvisioningProgress,
} from './provisioningPhases'
import { useDemoHistoryFill } from './useDemoHistoryFill'
import { useProvisioningPhase } from './useEstimatedPhase'
import { setWelcomeDismissed } from './welcomeDismissal'
import { currentOrgSlug, projectPath, workspacePath } from '@/lib/navigation'

/** How often a reset the page stopped waiting for is checked on. */
const RESEED_POLL_MS = 5_000
/** How long it is checked on before Reset and Delete are offered again. */
const RESEED_WATCH_MS = 3 * 60_000

/**
 * Reset rebuilds the whole demo — plan, scan, history — like a create, so a
 * button that just says "Resetting…" for a minute reads as a hang. The wait
 * gets the create dialog's phase list: the server's own stage when a queued
 * rebuild reports one, the timed estimate otherwise. It is not dismissable
 * while the request runs: unlike a create there is nothing to abandon — the
 * demo is already mid-replacement.
 */
function DemoResetProgressDialog({ progress }: { progress: ProvisioningProgress | null }) {
  // Mounted only while the reset is in flight, so every run narrates from the
  // first phase.
  const phase = useProvisioningPhase(true, progress)
  return (
    <Dialog open>
      <DialogContent className="max-w-md" showCloseButton={false}>
        <DialogHeader>
          <DialogTitle>Resetting demo project</DialogTitle>
          <DialogDescription>
            Replacing this demo&apos;s plan and history with a fresh build from the demo warehouse.
            This takes {DEMO_PROVISION_ESTIMATE}.
          </DialogDescription>
        </DialogHeader>
        <ProvisioningPhaseList
          phaseIndex={phase.index}
          confirmed={phase.confirmed}
          percent={phase.percent}
          slowMessage={`Taking longer than usual. The page stops waiting after ${DEMO_PROVISION_TIMEOUT_LABEL}; the server may still finish.`}
        />
      </DialogContent>
    </Dialog>
  )
}

/**
 * A reset the browser stopped waiting for. The request had no timeout,
 * so a stalled connection left the modal above on screen forever with a page
 * reload as the only way out. Now it is bounded like a create, and what it
 * says afterwards is only what is known: the server may still be re-seeding.
 */
function DemoResetStalledDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Demo project reset is still running</DialogTitle>
          <DialogDescription>
            The page stopped waiting after {DEMO_PROVISION_TIMEOUT_LABEL}, but the server may still be
            rebuilding this demo. This page keeps checking and picks up the fresh demo when it
            lands; Reset and Delete stay off until then.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>
            Close
          </Button>
          <Button type="button" onClick={() => window.location.reload()}>
            Refresh now
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** The client maps an aborted fetch — here, our own timeout — to ApiError(408). */
function isTimeout(error: unknown): boolean {
  return error instanceof ApiError && error.status === 408
}

const DEMO_LIMITS: readonly string[] = [
  'Alert destinations record deliveries locally and are badged “Local · simulated” — nothing is sent to Slack, Jira or email.',
  'The demo warehouse holds generated data only, shared by every demo. It answers SQL like a real warehouse, read-only and time-limited; a query it cannot run returns a clear error.',
  'Implementation-ticket creation and AI features stay off until you connect a real tracker / enable AI on the server.',
]

/**
 * The recipe version a demo was seeded from, as a number to read: the server
 * sends "4", and a "v4" must not come out as "version v4".
 */
function demoDataVersion(recipeVersion: string | null | undefined): string | null {
  const version = recipeVersion?.trim().replace(/^v/i, '')
  return version ? version : null
}

/** What a settled reset does on a banner that is showing the demo it rebuilt. */
interface ResetOutcome {
  succeeded: () => void
  timedOut: (fromId: string) => void
}

/**
 * The banners on screen, by demo slug. A reset outlives the banner that started
 * it, and what it may touch depends on whether its demo is still being looked at.
 */
const bannersOnScreen = new Map<string, RefObject<ResetOutcome | null>>()

/**
 * The reset settled after the reader left its demo: drop what describes the
 * replaced rows of that demo only. The page, the branch selection and the rest
 * of the cache belong to whatever they are looking at now.
 */
function dropLeftDemo(queryClient: QueryClient, slug: string) {
  const isShell = (key: readonly unknown[]) =>
    keySegment(key, 0) === 'projects' || keySegment(key, 0) === 'project'
  // Demo slugs are random, so a key that names one belongs to it.
  void queryClient.resetQueries({
    predicate: ({ queryKey }) => queryKey.includes(slug) && !isShell(queryKey),
  })
  void queryClient.invalidateQueries({
    predicate: ({ queryKey }) =>
      keySegment(queryKey, 0) === 'projects' ||
      (keySegment(queryKey, 0) === 'project' && queryKey.includes(slug)),
  })
}

type DemoBannerProps = Parameters<typeof DemoBannerFor>[0]

/**
 * Keyed by the demo: one layout serves every project, and a running or timed-out
 * reset of one demo must not follow the reader onto another.
 */
export function DemoBanner(props: DemoBannerProps) {
  return <DemoBannerFor key={props.project.slug} {...props} />
}

function DemoBannerFor({
  project,
  resetTimeoutMs = DEMO_PROVISION_TIMEOUT_MS,
  reseedPollMs = RESEED_POLL_MS,
  reseedWatchMs = RESEED_WATCH_MS,
  scenario,
}: {
  project: Project
  /**
   * The scenario strip, placed inside this row rather than under it.
   * A slot, not an import, so the strip stays its own lazy chunk.
   */
  scenario?: ReactNode
  /** Overridable so tests can exercise the timeout without a fake clock. */
  resetTimeoutMs?: number
  /** Overridable for the same reason: checking on a timed-out reset. */
  reseedPollMs?: number
  reseedWatchMs?: number
}) {
  const { user } = useAuth()
  const queryClient = useQueryClient()
  // While the history fill runs (``demo_history_status``), poll the project for
  // its progress — the banner is the one poller, being on every demo surface
  // (useDemoHistoryFill); when it ends, every page's data changed under it (the
  // older weeks, the promo verdicts, the alerts the full baseline found), so
  // refetch. Here and nowhere else: the in-page notices only read.
  const { filling, progress: fillProgress } = useDemoHistoryFill(project)
  const fillEnded = project.demo_history_status === 'filling' && !filling
  useEffect(() => {
    if (fillEnded) void queryClient.invalidateQueries()
  }, [fillEnded, queryClient])
  const navigate = useNavigate()
  const { setBranchId } = useBranchContext()
  const { confirm, dialog } = useConfirm()
  const { resetScenario } = useDemoScenarioActions()
  const [limitsOpen, setLimitsOpen] = useState(false)
  const tourOpen = useTourOpen(project.slug)
  // The phone pill's disclosure. Ignored from `lg` up, where the bar is always
  // open.
  const [expanded, setExpanded] = useState(false)
  const panelId = useId()

  // The backend's own pair of gates (EditorUserDep + `require_member_manager`):
  // a creator since demoted to viewer is refused, so they are not offered it.
  const canManage = canManageProject(user, project)

  // A re-seed rewrites every entity with a NEW id, so anything still holding
  // an old one now points at a deleted row:
  //   - the branch id persisted in localStorage would make every
  //     branch-aware query fail with "Branch not found", so drop it;
  //   - the banner is mounted on every surface, so a reset can be triggered
  //     from a metric/event/scan detail page whose URL carries a now-dead
  //     id — leave for the overview rather than render a 404.
  // Harmless when nothing was replaced: the branch falls back to main, and
  // the dropped rows are simply fetched again.
  const dropReseededIds = () => {
    setBranchId(null, { updateUrl: false })
    void navigate(projectPath(currentOrgSlug(), project.slug, '/overview'))
    // Every cached row describes a deleted entity now — drop them outright
    // rather than merely marking them stale. Except three that describe no
    // seeded entity: the session (dropping it put the signed-in user
    // back to 'loading' and unmounted the app behind the route guard), and
    // the project list and this project, which the shell resolves the route
    // from — dropping those swapped the whole shell for "Loading project…".
    // The project survives a reset; its summary counts are refreshed instead.
    clearProtectedQueries(
      queryClient,
      // By position after the organization root, which every key starts with.
      (key) => keySegment(key, 0) === 'projects' || keySegment(key, 0) === 'project',
    )
    void queryClient.invalidateQueries({ queryKey: projectsKey() })
    void queryClient.invalidateQueries({ queryKey: projectKey(project.slug) })
  }

  // The guidance is data too: a re-seeded demo that came back
  // with every chapter still marked completed and the welcome panel still
  // dismissed was a fresh dataset with no way left into the coaching. Only
  // once a re-seed is KNOWN to have happened: the scenario's artifact ids
  // (scan job, metric) are still good if it rolled back.
  const resetGuidance = () => {
    resetScenario()
    setWelcomeDismissed(project.slug, false)
  }

  // A reset the page stopped waiting for is watched until the server shows
  // its outcome: the project row itself is replaced by a re-seed, so
  // a new id under the same slug means it landed. Holds the id from before.
  const [watchedFromId, setWatchedFromId] = useState<string | null>(null)
  // The stage a queued rebuild reports while the page waits on it; null for a
  // rebuild answered inside its request.
  const [resetProgress, setResetProgress] = useState<ProvisioningProgress | null>(null)

  const resetMut = useMutation({
    meta: SILENT_ERROR_META,
    // The id the reset started from, for the watch above.
    onMutate: () => {
      setResetProgress(null)
      return { fromId: project.id, slug: project.slug, org: currentOrgSlug() }
    },
    // Bounded like a create: past the timeout the abort surfaces as
    // ApiError(408), and the stalled dialog takes over from the progress one.
    mutationFn: async () => {
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), resetTimeoutMs)
      try {
        return await projectsApi.resetDemo(project.slug, controller.signal, (shell) =>
          setResetProgress(provisioningProgressOf(shell)),
        )
      } finally {
        clearTimeout(timer)
      }
    },
    onError: (error, _variables, context) => {
      if (!isTimeout(error) || !context) return
      const banner = bannersOnScreen.get(context.slug)?.current
      if (banner) {
        banner.timedOut(context.fromId)
        return
      }
      // Whether it landed is unknown, so the chapter progress stays.
      forgetStoredDemoBranch(context.slug, context.org)
      dropLeftDemo(queryClient, context.slug)
    },
    onSuccess: (_data, _variables, context) => {
      const banner = bannersOnScreen.get(context.slug)?.current
      if (banner) {
        banner.succeeded()
        return
      }
      forgetStoredDemoBranch(context.slug, context.org)
      forgetDemoGuidance(context.slug, context.org)
      dropLeftDemo(queryClient, context.slug)
    },
  })

  const outcomeRef = useRef<ResetOutcome | null>(null)
  useEffect(() => {
    outcomeRef.current = {
      succeeded: () => {
        dropReseededIds()
        resetGuidance()
      },
      // The server may still finish the re-seed — the likely case. Everything
      // that does not depend on knowing goes now, so neither "Close" nor
      // "Refresh now" leaves the page on cached rows or a stored branch id
      // for deleted entities; the rest waits for the watch below.
      timedOut: (fromId) => {
        dropReseededIds()
        setWatchedFromId(fromId)
      },
    }
  })
  useEffect(() => {
    bannersOnScreen.set(project.slug, outcomeRef)
    return () => {
      if (bannersOnScreen.get(project.slug) === outcomeRef) bannersOnScreen.delete(project.slug)
    }
  }, [project.slug])

  // What the watch does once it sees the re-seed land: the same as a reset
  // that answered in time, and the stalled dialog has nothing left to say.
  // Behind a ref so the polling effect does not restart on every render.
  const finishWatchRef = useRef<() => void>(() => {})
  useEffect(() => {
    finishWatchRef.current = () => {
      dropReseededIds()
      resetGuidance()
      if (resetMut.isError) resetMut.reset()
    }
  })

  useEffect(() => {
    if (watchedFromId === null) return
    let stopped = false
    const deadline = Date.now() + reseedWatchMs
    let timer: ReturnType<typeof setTimeout> | undefined
    const check = async () => {
      try {
        const current = await projectsApi.get(project.slug)
        if (stopped) return
        if (current.id !== watchedFromId) {
          stopped = true
          setWatchedFromId(null)
          finishWatchRef.current()
          return
        }
      } catch {
        // A failed check says nothing about the reset; keep watching.
      }
      if (stopped) return
      // Past the window the reset is taken as rolled back, and Reset and
      // Delete are offered again.
      if (Date.now() >= deadline) {
        setWatchedFromId(null)
        return
      }
      timer = setTimeout(() => void check(), reseedPollMs)
    }
    timer = setTimeout(() => void check(), reseedPollMs)
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [watchedFromId, project.slug, reseedPollMs, reseedWatchMs])

  const deleteMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => projectsApi.deleteDemo(project.slug),
    onSuccess: () => {
      // The project is gone; leave no branch selection behind pointing into it.
      setBranchId(null, { updateUrl: false })
      // Nor the tour position, chapter progress, welcome dismissal and hint
      // toggle stored under its random slug, which nothing would ever read
      // again.
      forgetDemoLocalState(project.slug)
      void queryClient.invalidateQueries({ queryKey: projectsKey() })
      void navigate(workspacePath())
    },
  })

  // A timed-out reset may still be running on the server: a second one (or a
  // delete) started now would race it.
  const reseedRunning = resetMut.isPending || watchedFromId !== null
  const busy = reseedRunning || deleteMut.isPending
  // What the "Manage demo" trigger says while one of its actions runs.
  const busyLabel = reseedRunning ? 'Resetting…' : deleteMut.isPending ? 'Deleting…' : null

  // A failed reset or delete says so until the user does something else here:
  // the message used to stay pinned under the banner through every
  // later action, and a reset failure went on captioning a delete that worked.
  //
  // Only a SETTLED failure is reset: `reset()` detaches the observer from a
  // mutation still in flight, which read as idle — Reset and Delete came back
  // enabled mid-reseed, and a later failure of it was shown nowhere.
  const clearMutationError = () => {
    if (resetMut.isError) resetMut.reset()
    if (deleteMut.isError) deleteMut.reset()
  }

  const toggleLimits = () => {
    clearMutationError()
    setLimitsOpen((open) => !open)
  }
  const openTour = () => {
    clearMutationError()
    setTourOpen(project.slug, true)
  }

  const handleReset = async () => {
    clearMutationError()
    const ok = await confirm({
      title: 'Reset demo project',
      message:
        'Rebuild this demo from scratch. All current events, metrics and alert rules in the demo are replaced: the plan is written again and its history scanned afresh from the demo warehouse. ' +
        `This runs in one go and takes ${DEMO_PROVISION_ESTIMATE}. It cannot be undone.`,
      confirmLabel: 'Reset demo project',
      variant: 'primary',
    })
    if (ok) resetMut.mutate()
  }

  const handleDelete = async () => {
    clearMutationError()
    const ok = await confirm({
      title: 'Delete demo project',
      message: `Permanently delete “${project.name}” — its plan, history and alert rules. The shared demo warehouse stays for other demos. You'll be returned to the projects list.`,
      confirmLabel: 'Delete demo project',
      variant: 'danger',
    })
    if (ok) deleteMut.mutate()
  }

  // demo_seeded_at is floored to the hour — the runtime tick anchors its bucket
  // grid to it — so using it as a freshness stamp made a demo created at 10:59
  // read "refreshed 59m ago" the instant it appeared, and runtime ticks never
  // moved it. demo_last_tick_at is when the data was actually last advanced;
  // until the first tick there is nothing to claim, so say so. "Generated",
  // not "created": a reset lands here too.
  // The older history is filled in after the demo opens; until then the
  // promo verdicts and the full set of alerts are still on their way.
  const freshnessLabel = filling
    ? `filling in history${fillProgress != null ? ` · ${fillProgress}%` : '…'}`
    : project.demo_last_tick_at
        ? `updated ${formatRelativeTime(project.demo_last_tick_at)}`
        : 'just generated'
  const dataVersion = demoDataVersion(project.demo_recipe_version)
  // Built by an older version: its data no longer moves, and Reset is the way
  // to the live demo.
  const outdated = isOutdatedDemoRecipe(project.demo_recipe_version)

  // A timed-out reset is told by its own dialog, not the one-line alert.
  const resetStalled = resetMut.isError && isTimeout(resetMut.error)
  const mutationError = (resetStalled ? null : resetMut.error) ?? deleteMut.error

  return (
    // `group/demo` lets the row ask whether the scenario slot rendered anything:
    // the strip decides that for itself, and the actions only need to give up
    // their labels when it did.
    // `data-demo-banner`: a docked coach card measures this to sit below the
    // banner rather than on its controls (#251).
    <div className="group/demo mb-4" data-demo-banner="">
      {dialog}
      {resetMut.isPending && <DemoResetProgressDialog progress={resetProgress} />}
      {resetStalled && <DemoResetStalledDialog onClose={() => resetMut.reset()} />}

      {/* The phone form: one pill instead of the bar, so the page
          title is the first thing on the screen. A disclosure button, so a
          screen reader hears what it opens and whether it is open. */}
      <button
        type="button"
        onClick={() => setExpanded((open) => !open)}
        aria-expanded={expanded}
        aria-controls={panelId}
        // An aria-label, not a hidden span: a name is built from each
        // element's trimmed text, so a span's " project tools" came out as
        // "Demoproject tools". It starts with the visible word.
        aria-label="Demo project tools"
        className="inline-flex min-h-8 items-center gap-1.5 rounded-full border px-3 py-1 text-body-sm font-medium lg:hidden bg-warning-soft border-warning"
      >
        <FlaskConical className="h-3.5 w-3.5" aria-hidden="true" />
        Demo
        {/* A chapter is in progress behind the fold: say so without words. */}
        <span
          aria-hidden="true"
          className="hidden h-1.5 w-1.5 rounded-full group-has-[[data-demo-scenario]]/demo:inline-block bg-accent"
        />
        <DisclosureChevron open={expanded} className="size-3 text-current" />
      </button>

      <div
        id={panelId}
        className={cn('rounded-lg border lg:mt-0 lg:block', expanded ? 'mt-2' : 'hidden', 'bg-warning-soft border-warning')}
      >
        <div className="@container/banner flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-1.5 lg:min-h-11 lg:flex-nowrap">
          {/* Both groups wrap below `lg` (#251): held to one line, the
              phone panel's content came to 462px in a 364px panel — the
              freshness cut, Reset half-shown, the owner's Delete off-screen. */}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 lg:shrink-0 lg:flex-nowrap">
            <DemoDataBadge />
            <span className={cn('shrink-0 text-body-sm font-medium', LABEL_WHEN_ROOMY)}>Demo project</span>
            {/* A detail, not a control: the first thing to go when the row is
                shared, and still on the phone panel, which has room. The data
                version shows only in an outdated demo's warning: a bare
                "recipe 4" chip here was the first thing a newcomer read, and
                read as a debug leftover. */}
            <span
              className={cn('inline-flex text-caption whitespace-nowrap', DETAIL_WHEN_ROOMY, 'text-fg-secondary')}
            >
              {freshnessLabel}
            </span>
          </div>

          {scenario}

          <div className="ml-auto flex flex-wrap items-center gap-1.5 lg:shrink-0 lg:flex-nowrap">
            <button
              type="button"
              onClick={toggleLimits}
              aria-expanded={limitsOpen}
              className={cn(
                'flex items-center gap-1 rounded-sm px-2 py-1 text-caption font-medium text-fg-secondary transition-colors hover:bg-surface-hover',
                WHILE_SCENARIO_HIDE,
              )}
            >
              <Info className="h-3.5 w-3.5" aria-hidden="true" />
              What’s simulated
              <DisclosureChevron open={limitsOpen} className="size-3" />
            </button>

            {/* The way back into the guided onboarding. It opens the tour and
                nothing else: restoring the welcome panel is the dialog's own
                choice. Offered to everyone: restoring guidance is not
                managing the demo. */}
            <Button
              type="button"
              variant="outline"
              size="sm"
              className={WHILE_SCENARIO_HIDE}
              onClick={openTour}
            >
              <Compass className="h-3.5 w-3.5" aria-hidden="true" />
              Tour &amp; chapters
            </Button>

            {/* While a chapter's strip shares the row there is no room for
                labelled secondary buttons, and icons alone were identified by
                tooltips only: they fold into this one menu, whose items are
                words. */}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  aria-label="More demo options"
                  className={WHILE_SCENARIO_SHOW}
                >
                  <MoreHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                  More
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" sideOffset={6} className="w-48">
                <DropdownMenuItem className="text-body-sm" onSelect={toggleLimits}>
                  <Info aria-hidden="true" />
                  What’s simulated
                </DropdownMenuItem>
                <DropdownMenuItem className="text-body-sm" onSelect={openTour}>
                  <Compass aria-hidden="true" />
                  Tour &amp; chapters
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

            {/* Reset and Delete sit behind one "Manage demo" menu (#238,
                #251): the banner is ahead of the page in tab order on every
                demo surface, and a keyboard user walked through two
                destructive buttons before reaching the page. Now it is one
                stop, and both still open a confirm. Only the demo's creator or
                an organization owner or admin is offered them. While a reset or delete runs
                the trigger says so, as the buttons used to. */}
            {canManage && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    title="Manage demo"
                    aria-label={busyLabel ? `Manage demo (${busyLabel})` : 'Manage demo'}
                  >
                    <MoreHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                    <BannerLabel>{busyLabel ?? 'Manage'}</BannerLabel>
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" sideOffset={6} className="w-56">
                  <DropdownMenuItem
                    className="text-body-sm"
                    disabled={busy}
                    onSelect={() => void handleReset()}
                  >
                    <RotateCcw aria-hidden="true" />
                    {reseedRunning ? 'Resetting…' : 'Reset demo project…'}
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  {/* Red, the hierarchy's destructive-in-a-list look; the solid
                      red is kept for the confirm it opens. */}
                  <DropdownMenuItem
                    variant="destructive"
                    className="text-body-sm"
                    disabled={busy}
                    onSelect={() => void handleDelete()}
                  >
                    <Trash2 aria-hidden="true" />
                    {deleteMut.isPending ? 'Deleting…' : 'Delete demo project…'}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        </div>

        {limitsOpen && (
          <ul
            className="space-y-1 border-t px-3 py-2 text-caption leading-[1.45] border-warning text-fg-secondary"
          >
            {DEMO_LIMITS.map((limit) => (
              <li key={limit} className="flex gap-1.5">
                <span aria-hidden="true">·</span>
                <span>{limit}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Outside the folding panel, like a failure: an older demo looks broken
          (its charts stop moving), so the reason shows with the pill closed. */}
      {outdated && (
        <div data-demo-outdated="" className="mt-1.5">
        <InlineAlert
          tone="warning"
          action={
            canManage ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void handleReset()}
              >
                <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                {reseedRunning ? 'Resetting…' : 'Reset demo project'}
              </Button>
            ) : undefined
          }
        >
          {dataVersion
            ? `This demo was built from demo data version ${dataVersion} (the current is ${CURRENT_DEMO_RECIPE_VERSION}), so its data no longer updates.`
            : 'This demo was built by an older version of tripl, so its data no longer updates.'}{' '}
          {canManage
            ? 'Reset it to rebuild it on the live demo warehouse.'
            : 'Its creator or an organization owner can reset it.'}
        </InlineAlert>
        </div>
      )}

      {/* Outside the folding panel: a failure is shown with the pill closed
          too. */}
      {mutationError && (
        <InlineAlert className="mt-1.5">{getErrorMessage(mutationError)}</InlineAlert>
      )}

      {/* The one ProductTour on the page: the welcome panel asks for it
          through tourOpen.ts instead of mounting its own. */}
      {tourOpen && (
        <ProductTour
          slug={project.slug}
          open
          onOpenChange={(open) => setTourOpen(project.slug, open)}
        />
      )}
    </div>
  )
}

/**
 * From `lg`, while the scenario strip shares the row, the secondary actions
 * (What's simulated, Tour & chapters) live in the "More" menu instead.
 */
const WHILE_SCENARIO_HIDE = 'lg:group-has-[[data-demo-scenario]]/demo:hidden'
const WHILE_SCENARIO_SHOW = 'hidden lg:group-has-[[data-demo-scenario]]/demo:inline-flex'

/**
 * Hidden on the one-line bar (from `lg`) while the scenario strip shares a
 * row narrower than 1700px: a single line cannot hold every label below that.
 * Everywhere else — the phone panel, which wraps, a row that wide, or a row
 * with no scenario in it — there is room, and it shows. `sr-only`, so a name
 * it carries stays a name.
 *
 * The row's own width, not the screen's: with the activity rail open beside
 * the page, a 1920px screen left the row 1312px, the screen-wide `2xl` brought
 * every label back, and the strip's step title ran into its own controls.
 */
const LABEL_WHEN_ROOMY =
  'lg:@max-[1700px]/banner:group-has-[[data-demo-scenario]]/demo:sr-only'

/** The same band for details that name nothing: taken out of the row there. */
const DETAIL_WHEN_ROOMY =
  'lg:@max-[1700px]/banner:group-has-[[data-demo-scenario]]/demo:hidden'

/**
 * A button label that gives way to its icon where the row is shared,
 * while the button keeps its accessible name; the `title` beside it names the
 * icon for a pointer.
 */
function BannerLabel({ children }: { children: ReactNode }) {
  return <span className={LABEL_WHEN_ROOMY}>{children}</span>
}
