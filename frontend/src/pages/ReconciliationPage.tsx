import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { TermHint } from '@/components/term-hint'
import { TERM_HINTS } from '@/lib/termHints'
import { Fragment, useState, useRef } from 'react'
import { NativeSelect, Panel } from '@/components/settings/kit'
import { Link, useParams } from 'react-router-dom'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, ChevronDown, GitCompare, Inbox } from 'lucide-react'
import { EmptyState } from '@/components/empty-state'
import { GoToScansButton } from '@/components/first-scan-actions'
import { InfoTip } from '@/components/info-tip'
import {
  MAX_SHADOW_BATCH,
  reconciliationApi,
  type CoverageBucket,
  type CoverageSummary,
  type DeadEvent,
  type ShadowEvent,
  type ShadowEventStatus,
} from '@/api/reconciliation'
import { eventTypesApi } from '@/api/eventTypes'
import { duplicatesApi } from '@/api/duplicates'
import { DuplicateHints } from '@/components/duplicates/DuplicateHints'
import { visibleDuplicates } from '@/components/duplicates/duplicateHints'
import type { DuplicateCheckResult } from '@/types'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { Chip } from '@/components/primitives/chip'
import { Dot } from '@/components/primitives/dot'
import { ErrorState } from '@/components/error-state'
import { EventName } from '@/components/event-name'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { FilterBar, FilterSearch } from '@/components/ui/filter-bar'
import { Switch } from '@/components/ui/switch'
import { SegmentedControl } from '@/components/ui/segmented-control'
import { planBranchesApi } from '@/api/planBranches'
import { useActiveBranchId } from '@/hooks/useBranch'
import { useConfirm, type ConfirmOptions } from '@/hooks/useConfirm'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { DEAD_EVENT_DAYS, dataMatchHelp, splitDeadEvents } from '@/lib/coverage'
import { formatRelativeTime } from '@/lib/datetime'
import { formatNumber } from '@/lib/format'
import { countOf } from '@/lib/plural'
import { eventNameLabel } from '@/lib/eventName'
import { getMonitoringPath } from '@/lib/monitoring'
import { coverageTone, toneVar } from '@/lib/statusLexicon'
import {
  branchEventsKey,
  deadEventsKey,
  eventTypesKey,
  planBranchesKey,
  projectDeadEventsKey,
  projectEventTypesKey,
  projectEventsKey,
  projectKey,
  projectQueryOptions,
  projectShadowEventsKey,
  reconciliationCoverageKey,
  shadowEventsKey,
  shadowEventsPagesKey,
} from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { hasExecutedScanJob } from '@/components/onboarding-utils'
import { useCanWriteProject } from '@/lib/permissions'
import { ReadOnlyNotice, SectionSkeleton } from '@/components/states'
import { currentOrgSlug, projectPath } from '@/lib/navigation'

const COVERAGE_DAYS = 14 as const
// Deliberately NOT COVERAGE_DAYS. Dead events answer a different question than
// the data-match card ("has this implemented event gone silent?" vs "what share
// of occurrences matched the plan?"), and Coverage's "Missing events"
// panel links straight into this one. While that panel used 30 days and this
// one 14, the hand-off silently widened the population — 14 days is a weaker
// silence test, so this list showed MORE events than the count the user clicked.
// Both now share one constant, which also matches the backend
// default and the Events page's "Silent > 30d" filter. The panel subtitle names
// the window, so the page never leaves the look-back implicit.
const DEAD_DAYS = DEAD_EVENT_DAYS
const SHADOW_TABS: readonly ShadowEventStatus[] = ['new', 'accepted', 'dismissed']
const SHADOW_TAB_LABEL: Record<ShadowEventStatus, string> = {
  new: 'New',
  accepted: 'Accepted',
  dismissed: 'Dismissed',
}
// Both panels show 50 rows at a time and ask for the next page with the same
// "Show N more": the inbox by offset on the server, the missing list over the
// array it already holds. One size keeps the two lists the same height.
const PAGE_SIZE = 50

type BulkAction = 'accept' | 'dismiss'
interface BulkProgress {
  action: BulkAction
  done: number
  total: number
}

// One-line clarifier for the headline number. It reads as "coverage" but is a
// different measure than the Coverage page's plan-coverage KPI, so spell out the
// distinction to stop the two governance views looking contradictory. Both
// pages' wording lives in lib/coverage, so neither can misdescribe the other.
const DATA_MATCH_HELP = dataMatchHelp(COVERAGE_DAYS)

// Ceiling for an imperfect match. `coverage_pct` arrives rounded to 2 dp, so a
// single unmatched occurrence in 672 million comes back as exactly 100.0 and any
// rounding of it prints "100%" — a perfect score over an imperfect match.
// 100% is reserved for matched === total; everything else is
// held just below it.
const MAX_IMPERFECT_MATCH_PCT = 99.9

/**
 * Headline percentage for the Data match card. "100%" is reserved for a
 * genuinely complete match; anything that would otherwise round UP to it is
 * rounded DOWN instead, so the headline never claims a perfect score over an
 * imperfect match.
 */
function formatMatchPct(summary: CoverageSummary): string {
  if (summary.total_count > 0 && summary.matched_count >= summary.total_count) {
    return '100%'
  }
  const rounded = Math.round(summary.coverage_pct)
  if (rounded < 100) return `${rounded}%`
  // Rounding up here would print a perfect score over an unmatched occurrence,
  // so round down to a tenth and hold the result below 100. A 672-million-row
  // window with one miss arrives as exactly 100.0 (the backend already rounded
  // to 2 dp) and lands on the 99.9 ceiling; a genuine 99.6 keeps its own value
  // instead of being inflated to it.
  const flooredToTenth = Math.floor(summary.coverage_pct * 10) / 10
  return `${Math.min(flooredToTenth, MAX_IMPERFECT_MATCH_PCT)}%`
}

// Coverage heatmap colour. Resolved through the shared status lexicon so good
// coverage reads green (success) — matching the overview KPI — instead of the
// brand/accent it painted before.
function coverageColor(pct: number): string {
  return toneVar(coverageTone(pct))
}

function bucketPct(bucket: CoverageBucket): number {
  if (bucket.total_count <= 0) return 0
  return Math.min(100, (bucket.matched_count / bucket.total_count) * 100)
}

/**
 * A day's match as a whole percent for labels. Like the headline, 100 is kept
 * for a day where every occurrence matched; an imperfect day never rounds up
 * to it.
 */
function bucketLabelPct(bucket: CoverageBucket): number {
  if (bucket.total_count > 0 && bucket.matched_count >= bucket.total_count) return 100
  return Math.min(Math.round(bucketPct(bucket)), 99)
}

function hasBucketData(bucket: CoverageBucket): boolean {
  return bucket.total_count > 0
}

export default function ReconciliationPage() {
  const { slug } = useParams<{ slug: string }>()
  const branchId = useActiveBranchId()
  const qc = useQueryClient()
  const { notifyStepCompleted } = useDemoScenarioActions()
  // Accept, dismiss and archive are EditorUserDep; a viewer reads the
  // reconciliation without the checkboxes and buttons that only answer 403.
  const canWrite = useCanWriteProject()

  // Dead events are computed on the main branch only (the endpoint takes no
  // `?branch`), so on a feature branch archiving them would write straight to
  // main from a view that reads as branch-scoped. The panel says so and does
  // not offer the action there.
  // A `?branch=` naming main's own id is still main: the switcher reads "main"
  // there, so the hint must not say otherwise.
  const branchesQuery = useQuery({
    queryKey: planBranchesKey(slug),
    queryFn: () => planBranchesApi.list(slug!),
    enabled: !!slug && !!branchId,
  })
  const selectedBranch = branchesQuery.data?.items.find((b) => b.id === branchId)
  const onFeatureBranch = branchId != null && selectedBranch?.kind !== 'main'
  const canArchive = canWrite && !onFeatureBranch
  const { confirm, dialog } = useConfirm()

  const [shadowStatus, setShadowStatus] = useState<ShadowEventStatus>('new')
  const [selectedShadow, setSelectedShadow] = useState<ReadonlySet<string>>(() => new Set())
  const [bulkProgress, setBulkProgress] = useState<BulkProgress | null>(null)
  const [bulkNotice, setBulkNotice] = useState<string | null>(null)
  const [acceptingId, setAcceptingId] = useState<string | null>(null)
  // Every row whose accept is under way: duplicate check (F12, #265), its
  // question, then the request. Several rows can be at it at once.
  const [checkingAcceptIds, setCheckingAcceptIds] = useState<ReadonlySet<string>>(() => new Set())
  // One question at a time: a second `confirm` would answer the first "no" and
  // swap the dialog under the cursor, and a duplicate check can answer late.
  const openQuestions = useRef<Promise<unknown>>(Promise.resolve())
  const askInTurn = (options: ConfirmOptions) => {
    const question = openQuestions.current.then(() => confirm(options))
    openQuestions.current = question
    return question
  }
  const [selectedEventType, setSelectedEventType] = useState<Record<string, string>>({})
  const [rowError, setRowError] = useState<Record<string, string>>({})
  // A Set, not an array: select-all used `includes` over arrays, O(n²) on a
  // large plan.
  const [selectedDead, setSelectedDead] = useState<ReadonlySet<string>>(() => new Set())
  const [deadShown, setDeadShown] = useState(PAGE_SIZE)
  const [deadError, setDeadError] = useState<string | null>(null)
  const [archiveNotice, setArchiveNotice] = useState<string | null>(null)
  // Narrows both lists by name over the whole list: the inbox asks the server
  // (debounced), the missing list already holds every row.
  const [search, setSearch] = useState('')
  const debouncedSearch = useDebouncedValue(search.trim())
  const [groupByType, setGroupByType] = useState(false)

  const coverageQuery = useQuery({
    queryKey: reconciliationCoverageKey(slug, COVERAGE_DAYS),
    queryFn: () => reconciliationApi.coverage(slug!, COVERAGE_DAYS),
    enabled: !!slug,
  })

  const shadowQuery = useInfiniteQuery({
    queryKey: shadowEventsPagesKey(slug, branchId, shadowStatus, debouncedSearch),
    queryFn: ({ pageParam }) =>
      reconciliationApi.shadowEvents(
        slug!,
        { status: shadowStatus, limit: PAGE_SIZE, offset: pageParam, search: debouncedSearch },
        branchId,
      ),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) => {
      const loaded = pages.reduce((sum, page) => sum + page.items.length, 0)
      return lastPage.items.length > 0 && loaded < lastPage.total ? loaded : undefined
    },
    // Keep the rows on screen while a new search loads, but only within the
    // same status tab and branch: another tab's rows must never stand in.
    placeholderData: (previous, previousQuery) => {
      const prefix = shadowEventsKey(slug, branchId, shadowStatus)
      const sameTab =
        !!previousQuery &&
        prefix.every((part, index) => previousQuery.queryKey[index] === part)
      return sameTab ? previous : undefined
    },
    enabled: !!slug,
  })

  const deadQuery = useQuery({
    queryKey: deadEventsKey(slug, DEAD_DAYS),
    queryFn: () => reconciliationApi.deadEvents(slug!, DEAD_DAYS),
    enabled: !!slug,
  })

  // Whether any scan has run here: the empty state below is for a project no
  // scan has read yet. The shell already holds this query (Layout), so
  // it is a cache hit; silent, since a failure only means the panels show.
  const projectQuery = useQuery({
    ...projectQueryOptions(slug),
    enabled: !!slug,
    meta: SILENT_ERROR_META,
  })

  const eventTypesQuery = useQuery({
    queryKey: eventTypesKey(slug, branchId),
    queryFn: () => eventTypesApi.list(slug!, branchId),
    enabled: !!slug,
    staleTime: 60_000,
  })

  // Everything a reconciliation write can change outside its own list.
  // Accept adds a planned event and archive retires some, so the
  // project summary behind Coverage's counts, the event and event-type lists,
  // the data match and the dead list all move; before this they sat stale for
  // up to a minute and Coverage contradicted the action just taken.
  const invalidatePlan = () => {
    void qc.invalidateQueries({ queryKey: projectKey(slug) })
    void qc.invalidateQueries({ queryKey: branchEventsKey(slug, branchId) })
    void qc.invalidateQueries({ queryKey: projectEventsKey(slug) })
    void qc.invalidateQueries({ queryKey: projectEventTypesKey(slug) })
    void qc.invalidateQueries({ queryKey: reconciliationCoverageKey(slug, COVERAGE_DAYS) })
    void qc.invalidateQueries({ queryKey: projectDeadEventsKey(slug) })
  }

  // Dismiss only flips a candidate's status, so it refreshes the inbox alone;
  // accept also adds a planned event and refreshes the plan as well.
  const invalidateShadow = () => {
    void qc.invalidateQueries({ queryKey: projectShadowEventsKey(slug) })
  }

  const clearRowError = (id: string) =>
    setRowError((prev) => {
      const next = { ...prev }
      delete next[id]
      return next
    })

  const acceptMutation = useMutation({
    mutationFn: ({
      id,
      eventTypeId,
      name,
    }: {
      id: string
      eventTypeId?: string
      name?: string
    }) => reconciliationApi.acceptShadowEvent(slug!, id, { event_type_id: eventTypeId, name }, branchId),
    onSuccess: (data, { id }) => {
      clearRowError(id)
      // A link creates nothing, so the plan shows no new row to explain it.
      setBulkNotice(data.linked ? 'Linked to the event the plan already has; nothing was created.' : null)
      invalidateShadow()
      invalidatePlan()
      // Accepting a shadow event lands the reconcile chapter's step — inert
      // outside the demo scenario (the reducer drops every other step).
      notifyStepCompleted('reconcile/accept-shadow')
    },
    onError: (err: unknown, { id }) => {
      const msg = err instanceof Error ? err.message : 'Accept failed'
      setRowError((prev) => ({ ...prev, [id]: msg }))
    },
  })

  const dismissMutation = useMutation({
    mutationFn: (id: string) => reconciliationApi.dismissShadowEvent(slug!, id, branchId),
    onSuccess: (_data, id) => {
      clearRowError(id)
      invalidateShadow()
    },
    onError: (err: unknown, id) => {
      const msg = err instanceof Error ? err.message : 'Dismiss failed'
      setRowError((prev) => ({ ...prev, [id]: msg }))
    },
  })

  // Dead-events list is resolved on the default branch (the deadEvents query
  // sends no `?branch`), so archive must target the same branch to keep the
  // selected ids valid — otherwise the atomic endpoint 404s. It is therefore
  // only offered on main (`canArchive`); revisit if dead-events ever becomes
  // branch-aware.
  const archiveMutation = useMutation({
    mutationFn: (eventIds: string[]) => reconciliationApi.archiveDeadEvents(slug!, eventIds),
    onSuccess: (result) => {
      setSelectedDead(new Set())
      setDeadError(null)
      setArchiveNotice(`${countOf(result.archived_count, 'event', 'events')} archived.`)
      invalidatePlan()
    },
    onError: (err: unknown) => {
      setDeadError(err instanceof Error ? err.message : 'Archive failed')
    },
  })

  // Before a shadow event joins the plan, ask whether the plan already has it
  // under another name (F12, #265): a scan that saw "Paywall Screen View" next
  // to a planned "Paywall View" should say so, not add a second entry
  // silently. Advisory and best-effort — a failed check accepts as before, and
  // the name is never offered for rewriting: it is what the app sends.
  const confirmNotDuplicate = async (item: ShadowEvent, eventTypeId: string | undefined) => {
    if (!slug || !eventTypeId) return true
    let result: DuplicateCheckResult | undefined
    try {
      const response = await duplicatesApi.check(
        slug,
        [{ name: item.event_name, event_type_id: eventTypeId }],
        branchId,
      )
      result = response.items[0]
    } catch {
      return true
    }
    if (!result || visibleDuplicates(result).length === 0) return true
    const duplicates = result.duplicates
    return askInTurn({
      title: 'Accept a possible duplicate?',
      message: (
        <>
          <p className="m-0">
            Accepting adds “{eventNameLabel(item.event_name)}” to the plan as an event of its own.
          </p>
          <DuplicateHints
            slug={slug}
            name={item.event_name}
            result={{ duplicates, lint: [], suggestion: null }}
          />
        </>
      ),
      confirmLabel: 'Accept anyway',
      variant: 'primary',
    })
  }

  const acceptWithCheck = async (item: ShadowEvent, eventTypeId: string | undefined) => {
    setCheckingAcceptIds((prev) => new Set(prev).add(item.id))
    try {
      if (!(await confirmNotDuplicate(item, eventTypeId))) return
      // The row's own error is set by the mutation's `onError`.
      await acceptMutation.mutateAsync({ id: item.id, eventTypeId }).catch(() => undefined)
    } finally {
      setCheckingAcceptIds((prev) => {
        const next = new Set(prev)
        next.delete(item.id)
        return next
      })
    }
  }

  const handleAccept = (item: ShadowEvent) => {
    if (!item.event_type_name && !selectedEventType[item.id]) {
      setAcceptingId(item.id)
      return
    }
    void acceptWithCheck(item, item.event_type_id ?? selectedEventType[item.id] ?? undefined)
  }

  const coverage = coverageQuery.data
  // The pages read as one list. Counts come from the newest page, which is the
  // most recent answer to "how many are there".
  const shadowPages = shadowQuery.data?.pages
  const lastShadowPage = shadowPages?.[shadowPages.length - 1]
  const needle = search.trim().toLowerCase()
  // The Missing list matches the label shown ('(unnamed event)' for a blank
  // name); the inbox matches the raw name on the server, so a blank name is
  // found only by the Missing list. Accepted: a blank name has nothing to search.
  const matchesSearch = (name: string) => !needle || eventNameLabel(name).toLowerCase().includes(needle)
  const shadow = shadowPages && lastShadowPage
    ? {
        items: shadowPages.flatMap((page) => page.items),
        total: lastShadowPage.total,
        new_count: lastShadowPage.new_count,
      }
    : undefined
  const dead = deadQuery.data
  const eventTypes = eventTypesQuery.data ?? []
  const loadedShadowCount = shadowPages?.reduce((sum, page) => sum + page.items.length, 0) ?? 0
  const shadowSearching = debouncedSearch !== ''
  const shadowIsEmpty = !!shadow && loadedShadowCount === 0 && !shadowQuery.isError && !shadowSearching
  const shadowNoMatch = !!shadow && loadedShadowCount === 0 && !shadowQuery.isError && shadowSearching
  // No scan has ever run, and so nothing read, nothing unexpected, nothing
  // silent: every panel would only report an absence of data. Keyed on an
  // executed scan, not on empty panels alone: a project whose shadow
  // events were all accepted or dismissed and that read nothing lately still
  // needs its Accepted / Dismissed history, and has scans. Decided once every
  // query answered, so a slow one never flashes the empty state over a
  // populated page.
  const projectSummary = projectQuery.data?.summary
  const nothingToReconcile =
    !!projectSummary &&
    !hasExecutedScanJob(projectSummary) &&
    !!coverage &&
    coverage.summary.total_count === 0 &&
    shadowStatus === 'new' &&
    shadowIsEmpty &&
    !!dead &&
    dead.items.length === 0 &&
    !deadQuery.isError

  // Bulk triage works on the "new" rows on screen. The selection is
  // read through the current rows, so an id that a refetch dropped is never
  // acted on.
  const shadowSelectable = canWrite && shadowStatus === 'new'
  const newShadowItems = (shadow?.items ?? []).filter((item) => item.status === 'new')
  const selectedShadowItems = newShadowItems.filter((item) => selectedShadow.has(item.id))
  // Accept needs an event type; an untyped row is accepted on its own, where
  // the type picker is.
  const acceptableShadowItems = selectedShadowItems.filter((item) => !!item.event_type_id)
  const allShadowSelected =
    newShadowItems.length > 0 && newShadowItems.every((item) => selectedShadow.has(item.id))
  const bulkRunning = bulkProgress !== null

  const toggleShadowSelection = (id: string) =>
    setSelectedShadow((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const selectShadowTab = (tab: ShadowEventStatus) => {
    setShadowStatus(tab)
    setSelectedShadow(new Set())
    setBulkNotice(null)
  }

  // One batch request per MAX_SHADOW_BATCH rows. The server handles
  // each row on its own, so one refused row does not sink the rest; each
  // refusal lands on its own row, in the server's words.
  const runBulk = async (action: BulkAction, items: ShadowEvent[]) => {
    if (!slug || items.length === 0) return
    setBulkNotice(null)
    setAcceptingId(null)
    let succeeded = 0
    let linked = 0
    setBulkProgress({ action, done: 0, total: items.length })
    const fallback = action === 'accept' ? 'Accept failed' : 'Dismiss failed'
    for (let start = 0; start < items.length; start += MAX_SHADOW_BATCH) {
      const chunk = items.slice(start, start + MAX_SHADOW_BATCH)
      try {
        const response = await reconciliationApi.batchShadowEvents(
          slug,
          {
            action,
            items: chunk.map((item) =>
              action === 'accept'
                ? { candidate_id: item.id, event_type_id: item.event_type_id ?? undefined }
                : { candidate_id: item.id },
            ),
          },
          branchId,
        )
        for (const result of response.results) {
          if (result.ok) {
            succeeded += 1
            if (result.linked) linked += 1
            clearRowError(result.candidate_id)
          } else {
            const msg = result.error ?? fallback
            setRowError((prev) => ({ ...prev, [result.candidate_id]: msg }))
          }
        }
      } catch (err) {
        // The request itself failed: nothing in this chunk is known to have
        // happened, so every row of it says so.
        const msg = err instanceof Error ? err.message : fallback
        setRowError((prev) => {
          const next = { ...prev }
          for (const item of chunk) next[item.id] = msg
          return next
        })
      }
      setBulkProgress({ action, done: Math.min(start + chunk.length, items.length), total: items.length })
    }
    setBulkProgress(null)
    setSelectedShadow(new Set())
    // Same demo-scenario step a single accept lands; inert outside the demo.
    if (action === 'accept' && succeeded > 0) notifyStepCompleted('reconcile/accept-shadow')
    const verb = action === 'accept' ? 'accepted' : 'dismissed'
    const failed = items.length - succeeded
    const linkedNote =
      linked > 0 ? ` ${formatNumber(linked)} linked to events the plan already has; nothing was created for them.` : ''
    setBulkNotice(
      `${countOf(succeeded, 'event', 'events')} ${verb}.${linkedNote}${failed > 0 ? ` ${formatNumber(failed)} failed; see the rows below.` : ''}`,
    )
    invalidateShadow()
    if (action === 'accept') invalidatePlan()
  }

  const allDeadItems = dead?.items ?? []
  // Listed here, but left out of the Home and Coverage counts.
  const deadPlaceholders = dead ? splitDeadEvents(dead).hiddenPlaceholders : 0
  // One type on every row ("Old") tells rows nothing apart; show it when it does.
  const deadTypesDiffer = new Set(allDeadItems.map((item) => item.event_type_name ?? '')).size > 1
  const grouped = groupByType && deadTypesDiffer
  const deadItems = allDeadItems
    .filter((item) => matchesSearch(item.name))
    // Stable: names keep the server's order inside each type.
    .sort((a, b) => (grouped ? (a.event_type_name ?? '').localeCompare(b.event_type_name ?? '') : 0))
  const shownDeadItems = deadItems.slice(0, deadShown)
  const shownDeadIds = shownDeadItems.map((item) => item.event_id)
  // Read the selection through the current list: an id that dropped out of a
  // refetch used to stay selected, and the atomic archive endpoint then 404ed
  // the whole batch.
  const selectedDeadIds = deadItems
    .map((item) => item.event_id)
    .filter((id) => selectedDead.has(id))
  const allDeadSelected =
    shownDeadIds.length > 0 && shownDeadIds.every((id) => selectedDead.has(id))
  const hasDeadSelection = selectedDeadIds.length > 0
  const someDeadSelected = shownDeadIds.some((id) => selectedDead.has(id))

  const toggleDeadSelection = (id: string) =>
    setSelectedDead((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const toggleSelectAllDead = (checked: boolean) =>
    setSelectedDead(checked ? new Set(shownDeadIds) : new Set())

  // Archive asks first and reports what it did: select-all plus one
  // click used to retire the whole list silently.
  const handleArchive = async () => {
    const ids = selectedDeadIds
    if (ids.length === 0) return
    const ok = await askInTurn({
      title: 'Archive missing events',
      message: `Archive ${countOf(ids.length, 'planned event', 'planned events')}? Archived events leave the active plan and stop counting towards Coverage.`,
      confirmLabel: 'Archive',
      variant: 'danger',
    })
    if (!ok) return
    setArchiveNotice(null)
    archiveMutation.mutate(ids)
  }

  return (
    <PageContainer>
      {dialog}
      {/* A main page, like Events and Data: no area eyebrow above the title. */}
      <PageHeader
        title="Reconciliation"
        titleAddon={slug && <TermHint slug={slug} {...TERM_HINTS.reconciliation} />}
        description="Compare what your plan defines against what your data sources actually send."
        actions={
          slug ? (
            <Button asChild variant="outline" size="sm">
              <Link to={projectPath(currentOrgSlug(), slug, '/coverage')} className="no-underline">
                <ArrowRight aria-hidden="true" />
                Coverage
              </Link>
            </Button>
          ) : undefined
        }
      />

      {!canWrite && <ReadOnlyNotice />}

      {nothingToReconcile ? (
        // A first-run project read "No unexpected events" and "No dead
        // events" (now "missing") under a big "0%": reassurance that was really an absence
        // of data. One state that says what the page needs instead.
        <EmptyState
          icon={GitCompare}
          title="Nothing to reconcile yet"
          description="Reconciliation compares your plan with what a scan reads from your data sources. No scan has run in this project yet; run one first."
          action={slug ? <GoToScansButton slug={slug} /> : undefined}
        />
      ) : (
        <>
          {/* Data match — share of tracked occurrences that matched a planned event (distinct from plan coverage) */}
          {/* The window is a static label on the panel it describes, not a disabled
              button that read as a greyed-out date picker. Dead events
              runs on the shared DEAD_EVENT_DAYS window and names it itself, so a
              page-level "Last 14 days" would misdescribe that panel. */}
          <Panel
            title="Data match"
            right={<Chip size="xs">Last {COVERAGE_DAYS} days</Chip>}
            subtitle={
              coverage
                ? `${formatNumber(coverage.summary.matched_count)} of ${formatNumber(coverage.summary.total_count)} tracked event occurrences matched a planned event`
                : undefined
            }
          >
            {coverageQuery.isError && (
              <div className="p-4">
                <ErrorState
                  title="Data match unavailable"
                  error={coverageQuery.error}
                  onRetry={() => {
                    void coverageQuery.refetch()
                  }}
                  compact
                />
              </div>
            )}
            {coverageQuery.isLoading && (
              <SectionSkeleton variant="rows" rows={2} label="Loading data match…" />
            )}
            {coverage && (
              <div className="flex items-center gap-6 p-4">
                <div className="flex min-w-[120px] flex-col gap-0.5">
                  {/* The hero figure: the display step of the type scale,
                      sans with tabular digits rather than mono. */}
                  {/* No occurrences is not a result: a neutral "—", not a big
                      accent "0%". */}
                  <span
                    className={`tnum text-display font-semibold leading-none ${
                      coverage.summary.total_count > 0 ? 'text-accent' : 'text-fg-faint'
                    }`}
                  >
                    {coverage.summary.total_count > 0 ? formatMatchPct(coverage.summary) : '—'}
                  </span>
                  <span className="inline-flex items-center gap-1 text-caption text-fg-tertiary">
                    occurrences matched
                    <InfoTip help={DATA_MATCH_HELP} label="About matched occurrences" />
                  </span>
                </div>
                <CoverageStrip items={coverage.items} days={coverage.days} />
              </div>
            )}
          </Panel>

          <FilterBar>
            <FilterSearch things="events" value={search} onValueChange={(value) => {
                setSearch(value)
                setDeadShown(PAGE_SIZE)
                setSelectedShadow(new Set())
                setSelectedDead(new Set())
              }} />
          </FilterBar>

          <div
            // items-start: a one-line panel no longer stretches to its
            // neighbour's height.
            className={`grid grid-cols-1 items-start gap-3 ${
              shadowIsEmpty
                ? 'lg:grid-cols-[auto_minmax(0,1fr)]'
                : 'lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]'
            }`}
          >
            {/* Undocumented events (the API calls them shadow events) */}
            <Panel
              title="Undocumented events"
              subtitle="Seen in data, not in the tracking plan"
              // No panel tone: a queue beside the neutral Missing events panel, not
              // an alert. The warning sits on the New count alone.
              right={
                // Three views of one inbox: the shared segmented control
                // rather than a fourth hand-rolled look. Switching mid-run would
                // clear the selection and land the run's result notice in the
                // other view's panel, so it is disabled while one runs.
                <SegmentedControl
                  aria-label="Undocumented event status"
                  size="sm"
                  value={shadowStatus}
                  onChange={selectShadowTab}
                  options={SHADOW_TABS.map((tab) => ({
                    value: tab,
                    disabled: bulkRunning,
                    label: (
                      <>
                        {SHADOW_TAB_LABEL[tab]}
                        {/* The space sits outside the span: inside it, the
                            accessible name collapsed to "New250". */}
                        {tab === 'new' && shadow && shadow.new_count > 0 && (
                          <>
                            {' '}
                            <Chip tone="warning" size="xs" className="tnum">
                              {formatNumber(shadow.new_count)}
                            </Chip>
                          </>
                        )}
                      </>
                    ),
                  }))}
                />
              }
            >
              {shadowQuery.isError && (
                <div className="p-4">
                  <ErrorState
                    title="Undocumented events unavailable"
                    error={shadowQuery.error}
                    onRetry={() => {
                      void shadowQuery.refetch()
                    }}
                    compact
                  />
                </div>
              )}
              {shadowQuery.isLoading && (
                <SectionSkeleton variant="rows" rows={3} label="Loading undocumented events…" />
              )}
              {shadowIsEmpty &&
                (shadowStatus === 'new' ? (
                  <EmptyState
                    size="sm"
                    icon={Inbox}
                    headingLevel={3}
                    title="No new undocumented events"
                    description={`No undocumented events seen in the last ${COVERAGE_DAYS} days.`}
                  />
                ) : (
                  <EmptyState size="sm" headingLevel={3} title={`No ${shadowStatus} events`} />
                ))}
              {shadowNoMatch && (
                <EmptyState size="sm" headingLevel={3} title={`No undocumented event matches “${debouncedSearch}”`} />
              )}
              {shadowSelectable && newShadowItems.length > 0 && (
                <div className="flex flex-wrap items-center gap-2.5 px-4 py-2">
                  <Checkbox
                    // Mixed while only some rows are picked, and a click from there
                    // clears the selection rather than selecting everything.
                    checked={
                      allShadowSelected ? true : selectedShadowItems.length > 0 ? 'indeterminate' : false
                    }
                    onCheckedChange={() =>
                      setSelectedShadow(
                        selectedShadowItems.length === 0
                          ? new Set(newShadowItems.map((item) => item.id))
                          : new Set(),
                      )
                    }
                    disabled={bulkRunning}
                    aria-label="Select all shown undocumented events"
                  />
                  {/* The inbox's one primary; the rows' own Accept is outline. */}
                  <Button
                    size="sm"
                    disabled={bulkRunning || acceptableShadowItems.length === 0}
                    onClick={() => {
                      void runBulk('accept', acceptableShadowItems)
                    }}
                    title="Accept the selected events that already have an event type"
                  >
                    {acceptableShadowItems.length > 0
                      ? `Accept ${acceptableShadowItems.length} selected`
                      : 'Accept selected'}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={bulkRunning || selectedShadowItems.length === 0}
                    onClick={() => {
                      void runBulk('dismiss', selectedShadowItems)
                    }}
                  >
                    {selectedShadowItems.length > 0
                      ? `Dismiss ${selectedShadowItems.length} selected`
                      : 'Dismiss selected'}
                  </Button>
                  {selectedShadowItems.length > acceptableShadowItems.length && !bulkRunning && (
                    <span className="text-micro text-fg-tertiary">
                      Rows without an event type are accepted one at a time.
                    </span>
                  )}
                </div>
              )}
              {(bulkProgress || bulkNotice) && (
                <div role="status" className="px-4 pb-2 text-caption text-fg-secondary">
                  {bulkProgress
                    ? `${bulkProgress.action === 'accept' ? 'Accepting' : 'Dismissing'} ${bulkProgress.done} of ${bulkProgress.total}…`
                    : bulkNotice}
                </div>
              )}
              {shadow?.items.map((item) => {
                const isActing =
                  bulkRunning ||
                  checkingAcceptIds.has(item.id) ||
                  (acceptMutation.isPending && acceptMutation.variables?.id === item.id) ||
                  (dismissMutation.isPending && dismissMutation.variables === item.id)
                const needsEventTypeSelect = acceptingId === item.id && !item.event_type_name
                return (
                  <ShadowRow
                    key={item.id}
                    item={item}
                    slug={slug}
                    isActing={isActing}
                    needsEventTypeSelect={needsEventTypeSelect}
                    eventTypes={eventTypes}
                    selectedEventTypeId={selectedEventType[item.id] ?? ''}
                    error={rowError[item.id]}
                    onAccept={canWrite ? () => handleAccept(item) : undefined}
                    onDismiss={canWrite ? () => {
                      setAcceptingId(null)
                      dismissMutation.mutate(item.id)
                    } : undefined}
                    onSelectEventType={(value) =>
                      setSelectedEventType((prev) => ({ ...prev, [item.id]: value }))
                    }
                    onConfirm={() => {
                      const eventTypeId = selectedEventType[item.id]
                      if (!eventTypeId) return
                      setAcceptingId(null)
                      void acceptWithCheck(item, eventTypeId)
                    }}
                    onCancel={() => setAcceptingId(null)}
                    confirmDisabled={!selectedEventType[item.id] || acceptMutation.isPending}
                    selected={selectedShadow.has(item.id)}
                    // The checkbox stays mounted but disabled during a bulk run, so
                    // the rows do not shift sideways while it runs.
                    selectDisabled={bulkRunning}
                    onToggleSelect={
                      shadowSelectable && item.status === 'new'
                        ? () => toggleShadowSelection(item.id)
                        : undefined
                    }
                  />
                )
              })}
              {shadow && (
                <ListFooter
                  shown={loadedShadowCount}
                  total={shadow.total}
                  pageSize={PAGE_SIZE}
                  loading={shadowQuery.isFetchingNextPage}
                  disabled={bulkRunning || shadowQuery.isFetching || !shadowQuery.hasNextPage}
                  onMore={() => {
                    void shadowQuery.fetchNextPage()
                  }}
                />
              )}
            </Panel>

            {/* Missing events (the API calls them dead events) */}
            <Panel
              title="Missing events"
              // Name the window and the population. Coverage links here from its
              // "Missing events" panel, so leaving this as "not seen recently"
              // made two adjacent surfaces look like they disagreed about the same
              // question. Both now compute over DEAD_EVENT_DAYS. This list
              // also keeps placeholder-named events, which Coverage and Home leave
              // out, so the subtitle says how many.
              subtitle={
                <>
                  <span className="block">{`Implemented events with no data in the last ${DEAD_DAYS} days${
                    onFeatureBranch ? ' · main branch' : ''
                  }`}</span>
                  {deadPlaceholders > 0 && (
                    <span className="block">
                      Includes {countOf(deadPlaceholders, 'event', 'events')} with placeholder names,
                      not counted on Home or Coverage.
                    </span>
                  )}
                </>
              }
              right={
                canArchive && deadItems.length > 0 ? (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!hasDeadSelection || archiveMutation.isPending}
                    onClick={() => {
                      void handleArchive()
                    }}
                    title="Archive the selected planned events"
                  >
                    {archiveMutation.isPending
                      ? 'Archiving…'
                      : hasDeadSelection
                        ? `Archive ${selectedDeadIds.length} selected`
                        : 'Archive selected'}
                  </Button>
                ) : undefined
              }
            >
              {allDeadItems.length > 0 && (
                // The advice says when archiving is right rather than "often
                // expected", which hinted it was often wrong without saying when.
                // "Planned" also disagreed with the "Implemented" subtitle.
                <div className="flex flex-col gap-1.5 px-4 py-2">
                  <p className="text-caption text-fg-tertiary">
                    Seasonal or rarely fired events can show up here; archive only what you have
                    retired.
                  </p>
                  {deadTypesDiffer && (
                    <label className="flex w-fit items-center gap-2 text-caption text-fg-secondary">
                      <Switch checked={groupByType} onCheckedChange={(checked) => {
                          setGroupByType(checked)
                          setDeadShown(PAGE_SIZE)
                        }} />
                      Group by event type
                    </label>
                  )}
                  {canArchive && deadItems.length > 0 && (
                    <div className="flex items-center gap-2.5">
                      <Checkbox
                        id="dead-select-all"
                        // Mixed while only some rows are picked; a click from there
                        // clears the selection.
                        checked={allDeadSelected ? true : someDeadSelected ? 'indeterminate' : false}
                        onCheckedChange={() => toggleSelectAllDead(!someDeadSelected)}
                        aria-label="Select all shown missing events"
                      />
                      <label
                        htmlFor="dead-select-all"
                        className="text-caption text-fg-secondary"
                      >
                        Select all
                      </label>
                    </div>
                  )}
                </div>
              )}
              {canWrite && onFeatureBranch && deadItems.length > 0 && (
                <div className="px-4 pb-2 text-micro text-fg-tertiary">
                  Missing events are checked on the main branch, and archiving them changes main. Switch
                  to main to archive them.
                </div>
              )}
              {archiveNotice && (
                <div role="status" className="px-4 pb-2 text-caption text-fg-secondary">
                  {archiveNotice}
                </div>
              )}
              {deadError && (
                <div
                  className="px-4 pb-2 text-caption text-danger"
                  role="alert"
                >
                  {deadError}
                </div>
              )}
              {deadQuery.isError && (
                <div className="p-4">
                  <ErrorState
                    title="Missing events unavailable"
                    error={deadQuery.error}
                    onRetry={() => {
                      void deadQuery.refetch()
                    }}
                    compact
                  />
                </div>
              )}
              {deadQuery.isLoading && (
                <SectionSkeleton variant="rows" rows={3} label="Loading missing events…" />
              )}
              {dead && allDeadItems.length > 0 && deadItems.length === 0 && (
                <EmptyState size="sm" headingLevel={3} title={`No missing event matches “${search.trim()}”`} />
              )}
              {dead && dead.items.length === 0 && !deadQuery.isError && (
                <EmptyState size="sm" headingLevel={3} title={`No missing events in the last ${dead.days} days`} />
              )}
              {shownDeadItems.map((item, index) => (
                <Fragment key={item.event_id}>
                  {grouped && item.event_type_name !== shownDeadItems[index - 1]?.event_type_name && (
                    <div className="micro-label border-t px-4 pb-1 pt-2 text-fg-tertiary border-border-subtle">
                      {item.event_type_name ?? 'No event type'}
                    </div>
                  )}
                  <DeadRow
                    item={item}
                    slug={slug}
                    selected={selectedDead.has(item.event_id)}
                    onToggle={canArchive ? toggleDeadSelection : undefined}
                    showType={deadTypesDiffer && !grouped}
                  />
                </Fragment>
              ))}
              <ListFooter
                shown={shownDeadItems.length}
                total={deadItems.length}
                pageSize={PAGE_SIZE}
                onMore={() => setDeadShown((shown) => shown + PAGE_SIZE)}
              />
            </Panel>
          </div>
        </>
      )}
    </PageContainer>
  )
}


/** "Showing X of Y" and, while rows are hidden, "Show N more". Same in both panels. */
function ListFooter({
  shown,
  total,
  pageSize,
  onMore,
  loading = false,
  disabled = false,
}: {
  shown: number
  total: number
  pageSize: number
  onMore: () => void
  loading?: boolean
  disabled?: boolean
}) {
  if (shown >= total) return null
  return (
    <div className="flex flex-wrap items-center gap-2.5 border-t px-4 py-2 text-caption border-border-subtle text-fg-tertiary">
      <span>
        Showing {formatNumber(shown)} of {formatNumber(total)}
      </span>
      <Button size="xs" variant="outline" disabled={disabled} onClick={onMore}>
        {loading ? 'Loading…' : `Show ${formatNumber(Math.min(total - shown, pageSize))} more`}
      </Button>
    </div>
  )
}

// Coverage is "steady" when every bucket has data and rounds to the same
// whole percent — the histogram then carries no signal worth its visual
// weight. A bucket without data is never steady: the gap is the signal.
function hasCoverageVariation(items: CoverageBucket[]): boolean {
  const [head] = items
  if (items.length < 2 || !head) return false
  const first = bucketLabelPct(head)
  return items.some((bucket) => !hasBucketData(bucket) || bucketLabelPct(bucket) !== first)
}

type BucketUnit = 'hour' | 'day'

const HOUR_MS = 60 * 60 * 1000

/**
 * What one bucket spans, read off the spacing of the buckets themselves. The
 * backend buckets per scan run (hourly for the demo), not per day, so counting
 * buckets as days printed "on each of the last 335 days" inside a 14-day panel.
 * Anything under a day reads as hourly; a single bucket or unparsable
 * timestamps fall back to days.
 */
function bucketUnit(items: CoverageBucket[]): BucketUnit {
  let smallest = Number.POSITIVE_INFINITY
  for (let i = 1; i < items.length; i += 1) {
    const prev = items[i - 1]
    const next = items[i]
    if (!prev || !next) continue
    const gap = Date.parse(next.bucket) - Date.parse(prev.bucket)
    if (Number.isFinite(gap) && gap > 0) smallest = Math.min(smallest, gap)
  }
  return smallest < 24 * HOUR_MS ? 'hour' : 'day'
}

/** Spoken summary of the histogram: the window, the range, the latest bucket, and the gaps. */
function describeDataMatch(items: CoverageBucket[], days: number, unit: BucketUnit): string {
  const withData = items.filter(hasBucketData)
  const parts = [`Data match per ${unit} over the last ${countOf(days, 'day', 'days')}`]
  const latest = withData[withData.length - 1]
  if (latest) {
    const pcts = withData.map(bucketLabelPct)
    parts.push(
      `lowest ${Math.min(...pcts)}%`,
      `highest ${Math.max(...pcts)}%`,
      `latest ${bucketLabelPct(latest)}% on ${latest.bucket}`,
    )
  }
  const noData = items.length - withData.length
  if (noData > 0) parts.push(`${countOf(noData, unit, `${unit}s`)} without data`)
  return parts.join('; ')
}

// Faint reference lines on the fixed 0–100% scale, so a bar's height reads as
// a value rather than only relative to its neighbours.
const GRIDLINES_PCT = [100, 50] as const

function CoverageStrip({ items, days }: { items: CoverageBucket[]; days: number }) {
  const [head] = items
  if (!head) {
    return (
      <div className="flex-1 text-caption text-fg-tertiary">
        No data-match history yet.
      </div>
    )
  }
  const unit = bucketUnit(items)
  if (!hasCoverageVariation(items) && hasBucketData(head)) {
    // Constant coverage carries no per-bucket signal. A flat line across most
    // of the card said nothing without a scale, so say it in words.
    // The window comes from `days`, never from the bucket count.
    return (
      <div className="flex flex-1 items-center">
        <div
          role="img"
          aria-label="Data match steady across the window"
          className="inline-flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-caption border-border-subtle text-fg-secondary"
        >
          <Dot tone={coverageTone(bucketLabelPct(head))} size={6} />
          Stable in every {unit} with data
        </div>
      </div>
    )
  }
  return (
    <div className="flex-1">
      {/* role="img" with a spoken summary; the per-bucket values are in the
          visually hidden table below. The bars' `title`s cannot be reached by
          touch, keyboard or a screen reader, and their colour alone carried
          the tone. */}
      <div className="relative h-14" role="img" aria-label={describeDataMatch(items, days, unit)}>
        {GRIDLINES_PCT.map((line) => (
          <div
            key={line}
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 border-t border-dashed"
            style={{ bottom: `${line}%`, borderColor: 'var(--border-subtle)' }}
          />
        ))}
        <div className="relative flex h-full items-end gap-0.5">
          {items.map((bucket) => {
            if (!hasBucketData(bucket)) {
              // No occurrences is not "0% matched": a neutral dashed outline,
              // not the 2%-high danger-red bar it used to be.
              return (
                <div
                  key={bucket.bucket}
                  title={`${bucket.bucket}: no data`}
                  className="h-full flex-1 rounded-sm border border-dashed border-border"
                />
              )
            }
            const pct = bucketPct(bucket)
            return (
              <div
                key={bucket.bucket}
                title={`${bucket.bucket}: ${bucketLabelPct(bucket)}%`}
                className="flex-1 rounded-sm"
                style={{
                  height: `${Math.max(pct, 2)}%`,
                  background: coverageColor(pct),
                  opacity: 0.85,
                }}
              />
            )
          })}
        </div>
      </div>
      <table className="sr-only">
        <caption>Data match per {unit}</caption>
        <thead>
          <tr>
            <th scope="col">{unit === 'hour' ? 'Hour' : 'Day'}</th>
            <th scope="col">Matched</th>
          </tr>
        </thead>
        <tbody>
          {items.map((bucket) => (
            <tr key={bucket.bucket}>
              <td>{bucket.bucket}</td>
              <td>{hasBucketData(bucket) ? `${bucketLabelPct(bucket)}%` : 'no data'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div
        className="tnum mt-1.5 flex justify-between text-micro text-fg-tertiary"
      >
        <span>−{days}d</span>
        <span aria-hidden="true">scale 0–100%</span>
        <span>today</span>
      </div>
    </div>
  )
}

/** The rows the collector saw for this identity, one small key/value list each. */
function ShadowSamples({ id, samples }: { id: string; samples: ReadonlyArray<Record<string, string>> }) {
  return (
    <ul id={id} className="flex flex-col gap-1.5" aria-label="Sample properties">
      {samples.map((sample, index) => (
        <li
          key={index}
          className="rounded-md border px-2.5 py-1.5 border-border-subtle bg-bg-sunken"
        >
          <dl className="grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-caption">
            {Object.entries(sample).map(([key, value]) => (
              <Fragment key={key}>
                <dt className="mono truncate text-fg-tertiary">{key}</dt>
                <dd className="mono break-all text-fg">{value}</dd>
              </Fragment>
            ))}
          </dl>
        </li>
      ))}
    </ul>
  )
}

function ShadowRow({
  item,
  slug,
  isActing,
  needsEventTypeSelect,
  eventTypes,
  selectedEventTypeId,
  error,
  onAccept,
  onDismiss,
  onSelectEventType,
  onConfirm,
  onCancel,
  confirmDisabled,
  selected = false,
  selectDisabled = false,
  onToggleSelect,
}: {
  item: ShadowEvent
  slug: string | undefined
  isActing: boolean
  needsEventTypeSelect: boolean
  eventTypes: ReadonlyArray<{ id: string; display_name: string }>
  selectedEventTypeId: string
  error?: string
  /** Omitted for a viewer, as is `onDismiss`. */
  onAccept?: () => void
  onDismiss?: () => void
  onSelectEventType: (value: string) => void
  onConfirm: () => void
  onCancel: () => void
  confirmDisabled: boolean
  selected?: boolean
  selectDisabled?: boolean
  /** Omitted when the row cannot be bulk-selected (a viewer, a resolved row). */
  onToggleSelect?: () => void
}) {
  const [samplesOpen, setSamplesOpen] = useState(false)
  const samples = item.sample_properties ?? []
  const samplesId = `shadow-samples-${item.id}`
  return (
    // Row height follows the Density setting.
    <div
      className="flex min-h-(--row-h) flex-col justify-center gap-2 border-t px-4 py-2 border-border-subtle"
    >
      {/* One line from sm up. On a phone the type and the actions wrap under
          the name, which otherwise shrank to a ~90px column of metadata. */}
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 sm:flex-nowrap">
        {onToggleSelect && (
          <Checkbox
            checked={selected}
            onCheckedChange={onToggleSelect}
            disabled={selectDisabled}
            aria-label={`Select ${eventNameLabel(item.event_name)}`}
          />
        )}
        {/* The phone basis leaves room for the checkbox (16px + the 10px gap)
            and nothing else, so the group after it starts a line of its own. */}
        <div className="min-w-0 flex-1 max-sm:basis-[calc(100%-1.625rem)]">
          <span className="mono text-body-sm text-fg">
            <EventName name={item.event_name} />
          </span>
          {/* Each separator opens the item after it, so a wrapped line
              starts with "·" instead of leaving one dangling at the end of
              the line above. The scan links to where it was seen. */}
          <div
            className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-micro [&>*+*]:before:mr-1.5 [&>*+*]:before:content-['·'] text-fg-tertiary"
          >
            {slug ? (
              <Link to={projectPath(currentOrgSlug(), slug, `/scans/${item.scan_config_id}`)} className="hover:underline">
                {item.scan_config_name}
              </Link>
            ) : (
              <span>{item.scan_config_name}</span>
            )}
            <span className="tnum">{formatNumber(item.observed_count)} seen</span>
            <span>last seen {formatRelativeTime(item.last_seen_at)}</span>
            {/* Nobody accepted it: a collection found the plan already had it. */}
            {item.auto_resolved && <span>auto-resolved: the plan already has this event</span>}
            {/* What the event looks like before it is accepted: the rows the
                latest collection saw for it. */}
            {samples.length > 0 && (
              // Never wrapped: its "·" is drawn inside it, and a wrapped label
              // left the dot stranded beside a two-line button.
              <button
                type="button"
                className="inline-flex items-center gap-0.5 whitespace-nowrap hover:underline"
                aria-expanded={samplesOpen}
                aria-controls={samplesId}
                onClick={() => setSamplesOpen(open => !open)}
              >
                {samplesOpen ? 'Hide samples' : `Show ${countOf(samples.length, 'sample', 'samples')}`}
                <ChevronDown
                  aria-hidden
                  className={`size-3 transition-transform ${samplesOpen ? 'rotate-180' : ''}`}
                />
              </button>
            )}
          </div>
        </div>
        {/* The type under the name on a phone, the actions at the right. */}
        <div
          className={`flex shrink-0 items-center gap-2.5 max-sm:w-full max-sm:justify-between${
            onToggleSelect ? ' max-sm:pl-6.5' : ''
          }`}
        >
          {item.event_type_name ? (
            // Labelled: a bare "Click" chip did not say it was the event type.
            <Chip variant="outline" size="xs">type: {item.event_type_name}</Chip>
          ) : (
            <span className="shrink-0 text-micro text-fg-tertiary">
              no type
            </span>
          )}
          {item.status === 'new' && onAccept && onDismiss && (
            <div className="flex shrink-0 gap-1.5">
              {/* Exactly one row coaches: the seeded shadow candidate. */}
              <ScenarioCoachMark
                step="reconcile/accept-shadow"
                when={item.event_name === SCENARIO_SEEDED.shadowCandidateName}
              >
                {/* Outline: a column of solid primaries down a long inbox left
                    no primary at all. The bulk "Accept N selected" is the
                    queue's action. */}
                <Button size="sm" variant="outline" disabled={isActing} onClick={onAccept}>
                  Accept
                </Button>
              </ScenarioCoachMark>
              <Button size="sm" variant="ghost" disabled={isActing} onClick={onDismiss}>
                Dismiss
              </Button>
            </div>
          )}
        </div>
      </div>
      {samplesOpen && samples.length > 0 && <ShadowSamples id={samplesId} samples={samples} />}
      {needsEventTypeSelect && (
        <div className="flex flex-wrap items-center gap-2">
          <label
            htmlFor={`event-type-select-${item.id}`}
            className="text-caption text-fg-tertiary"
          >
            Choose event type:
          </label>
          <NativeSelect
            id={`event-type-select-${item.id}`}
            size="sm"
            value={selectedEventTypeId}
            onChange={onSelectEventType}
            options={[
              { value: '', label: 'Select…', disabled: true },
              ...eventTypes.map((et) => ({ value: et.id, label: et.display_name })),
            ]}
          />
          <Button size="sm" variant="default" disabled={confirmDisabled} onClick={onConfirm}>
            Confirm
          </Button>
          <Button type="button" size="sm" variant="outline" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      )}
      {error && <span role="alert" className="text-caption text-destructive">{error}</span>}
    </div>
  )
}

function DeadRow({
  item,
  slug,
  selected,
  onToggle,
  showType,
}: {
  item: DeadEvent
  showType: boolean
  slug: string | undefined
  selected: boolean
  /** Omitted for a viewer: selecting is only ever for Archive. */
  onToggle?: (id: string) => void
}) {
  const isNever = !item.last_seen_at
  return (
    <div
      className="flex min-h-(--row-h) items-center gap-2.5 border-t px-4 py-2 border-border-subtle"
    >
      {onToggle && (
        <Checkbox
          checked={selected}
          onCheckedChange={() => onToggle(item.event_id)}
          aria-label={`Select ${eventNameLabel(item.name)}`}
        />
      )}
      <Dot tone="neutral" size={6} />
      <Link
        to={slug ? getMonitoringPath(slug, { scope_type: 'event', scope_ref: item.event_id }) : '#'}
        className="min-w-0 flex-1 truncate text-body-sm hover:underline text-fg-secondary"
        title={eventNameLabel(item.name)}
      >
        <EventName name={item.name} />
      </Link>
      {showType && item.event_type_name && (
        <Chip variant="outline" size="xs">{item.event_type_name}</Chip>
      )}
      <span className={`tnum shrink-0 text-micro ${isNever ? 'text-warning' : 'text-fg-faint'}`}>
        {formatRelativeTime(item.last_seen_at)}
      </span>
    </div>
  )
}
