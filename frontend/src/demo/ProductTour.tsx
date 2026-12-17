/**
 * "Tour & chapters": the one place to start the guided demo.
 *
 * The hands-on chapters come first: each one hands off to the coached scenario
 * on one product area, and the demo bar and guide card take over from there.
 * Below them, every surface and the metric building blocks are one click away
 * for a reader who would rather look around than be coached. (It used to carry
 * a second, eleven-step "Quick overview" slideshow and a docked card that
 * followed the reader around; with the chapters it made two guidance systems.)
 *
 * One dialog, one instance: the demo banner mounts it and everything else —
 * the Overview's welcome panel included — asks for it through `tourOpen.ts`.
 */

import { Link, useNavigate } from 'react-router-dom'
import { Compass } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { ChapterPicker } from './ChapterPicker'
import { useDemoScenario, useDemoScenarioActions } from './demoScenarioContext'
import type { ChapterListEntry } from './scenarioModel'
import { buildMetricBuildingBlocks, buildTourSteps, type TourStep } from './tourSteps'
import { setWelcomeDismissed, useWelcomeDismissed } from './welcomeDismissal'
import { currentOrgSlug, projectPath } from '@/lib/navigation'

interface ProductTourProps {
  slug: string
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** The index lists each surface once; action steps have no surface of their own. */
function indexEntries(steps: readonly TourStep[]): TourStep[] {
  const seen = new Set<string>()
  return steps.filter((step) => {
    if (step.action || seen.has(step.to)) return false
    seen.add(step.to)
    return true
  })
}

const INDEX_LINK_CLASS =
  'rounded-full border px-2.5 py-1 text-caption font-medium no-underline transition-colors hover:bg-surface-hover'

export function ProductTour({ slug, open, onOpenChange }: ProductTourProps) {
  const steps = buildTourSteps(slug)
  const blocks = buildMetricBuildingBlocks(slug)
  const navigate = useNavigate()
  const { available: scenarioAvailable, chapters } = useDemoScenario()
  const { startChapter } = useDemoScenarioActions()
  const welcomeDismissed = useWelcomeDismissed(slug)

  const dismiss = () => onOpenChange(false)

  /** Picking a chapter hands the user to the demo bar and guide, on its first surface. */
  const openChapter = (chapterEntry: ChapterListEntry) => {
    startChapter(chapterEntry.id)
    onOpenChange(false)
    void navigate(chapterEntry.to)
  }

  /** Bring the welcome panel back — its own choice, not bundled with opening the dialog. */
  const showWelcome = () => {
    setWelcomeDismissed(slug, false)
    onOpenChange(false)
    void navigate(projectPath(currentOrgSlug(), slug, '/overview'))
  }

  const surfaces = indexEntries(steps)

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? onOpenChange(true) : dismiss())}>
      <DialogContent className="min-w-0 max-w-lg overflow-x-hidden">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Compass className="h-4 w-4 text-accent" aria-hidden="true" />
            Tour &amp; chapters
          </DialogTitle>
          <DialogDescription>
            {scenarioAvailable
              ? 'Pick a hands-on chapter and the demo bar coaches you through it, or jump to any surface.'
              : 'Jump to any surface or metric building block.'}
          </DialogDescription>
        </DialogHeader>

        {scenarioAvailable && (
          <div className="min-w-0 rounded-card border border-border-subtle bg-accent-soft p-3">
            <p className="mb-2 text-body-sm font-medium">Hands-on chapters</p>
            <ChapterPicker chapters={chapters} onPick={openChapter} />
          </div>
        )}

        {welcomeDismissed && (
          <button
            type="button"
            onClick={showWelcome}
            className="self-start rounded-sm px-1 text-body-sm font-medium text-accent underline-offset-2 hover:underline"
          >
            Show the welcome panel on Home
          </button>
        )}

        <div className="min-w-0 border-t border-border-subtle pt-3">
          <p className="mb-2 micro-label text-fg-tertiary">Surfaces</p>
          <ul className="flex flex-wrap gap-1.5">
            {surfaces.map((s) => (
              <li key={s.id}>
                <Link
                  to={s.to}
                  onClick={dismiss}
                  title={s.blurb}
                  className={`${INDEX_LINK_CLASS} border-border-subtle bg-surface text-fg-muted`}
                >
                  {s.title}
                </Link>
              </li>
            ))}
          </ul>
          <p className="mb-2 mt-3 micro-label text-fg-tertiary">Metric building blocks</p>
          <ul className="flex flex-wrap gap-1.5">
            {blocks.map((b) => (
              <li key={b.id}>
                <Link
                  to={b.to}
                  onClick={dismiss}
                  title={b.blurb}
                  className={`${INDEX_LINK_CLASS} border-transparent bg-accent-soft text-accent`}
                >
                  {b.label}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      </DialogContent>
    </Dialog>
  )
}
