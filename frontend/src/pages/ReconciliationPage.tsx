import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { TermHint } from '@/components/term-hint'
import { TERM_HINTS } from '@/lib/termHints'
import { useState, useRef } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, GitCompare } from 'lucide-react'
import { EmptyState } from '@/components/empty-state'
import { GoToScansButton } from '@/components/first-scan-actions'
import {
  MAX_SHADOW_BATCH,
  reconciliationApi,
  type ShadowEvent,
  type ShadowEventStatus,
} from '@/api/reconciliation'
import { eventTypesApi } from '@/api/eventTypes'
import { duplicatesApi } from '@/api/duplicates'
import { visibleDuplicates } from '@/components/duplicates/duplicateHints'
import type { DuplicateCheckResult } from '@/types'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'
import { Button } from '@/components/ui/button'
import { FilterBar, FilterSearch } from '@/components/ui/filter-bar'
import { planBranchesApi } from '@/api/planBranches'
import { useActiveBranchId } from '@/hooks/useBranch'
import { useConfirm, type ConfirmOptions } from '@/hooks/useConfirm'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { formatNumber } from '@/lib/format'
import { countOf } from '@/lib/plural'
import {
  branchEventsKey,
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
import { ReadOnlyNotice } from '@/components/states'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { DataMatchPanel } from './reconciliation-parts/DataMatchPanel'
import { DuplicateAcceptMessage } from './reconciliation-parts/DuplicateAcceptMessage'
import { MissingEventsPanel } from './reconciliation-parts/MissingEventsPanel'
import { ShadowEventsPanel } from './reconciliation-parts/ShadowEventsPanel'
import { useDeadEventsState } from './reconciliation-parts/useDeadEventsState'
import {
  COVERAGE_DAYS,
  PAGE_SIZE,
  type BulkAction,
  type BulkProgress,
} from './reconciliation-parts/reconciliationHelpers'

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

  const deadState = useDeadEventsState({
    slug,
    search,
    groupByType,
    askInTurn,
    invalidatePlan,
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
        <DuplicateAcceptMessage slug={slug} name={item.event_name} duplicates={duplicates} />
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
  const shadow = shadowPages && lastShadowPage
    ? {
        items: shadowPages.flatMap((page) => page.items),
        total: lastShadowPage.total,
        new_count: lastShadowPage.new_count,
      }
    : undefined
  const { dead } = deadState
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
    !deadState.deadQuery.isError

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
          <DataMatchPanel
            coverage={coverage}
            isError={coverageQuery.isError}
            error={coverageQuery.error}
            isLoading={coverageQuery.isLoading}
            onRetry={() => {
              void coverageQuery.refetch()
            }}
          />

          <FilterBar>
            <FilterSearch things="events" value={search} onValueChange={(value) => {
                setSearch(value)
                deadState.resetSelection()
                setSelectedShadow(new Set())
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
            <ShadowEventsPanel
              slug={slug}
              shadowStatus={shadowStatus}
              onSelectTab={selectShadowTab}
              shadow={shadow}
              isError={shadowQuery.isError}
              error={shadowQuery.error}
              isLoading={shadowQuery.isLoading}
              isFetching={shadowQuery.isFetching}
              isFetchingNextPage={shadowQuery.isFetchingNextPage}
              hasNextPage={shadowQuery.hasNextPage}
              onRetry={() => {
                void shadowQuery.refetch()
              }}
              onFetchNextPage={() => {
                void shadowQuery.fetchNextPage()
              }}
              loadedShadowCount={loadedShadowCount}
              shadowIsEmpty={shadowIsEmpty}
              shadowNoMatch={shadowNoMatch}
              debouncedSearch={debouncedSearch}
              shadowSelectable={shadowSelectable}
              newShadowItems={newShadowItems}
              selectedShadowItems={selectedShadowItems}
              acceptableShadowItems={acceptableShadowItems}
              allShadowSelected={allShadowSelected}
              bulkRunning={bulkRunning}
              onToggleSelectAll={() =>
                setSelectedShadow(
                  selectedShadowItems.length === 0
                    ? new Set(newShadowItems.map((item) => item.id))
                    : new Set(),
                )
              }
              onBulkAccept={() => {
                void runBulk('accept', acceptableShadowItems)
              }}
              onBulkDismiss={() => {
                void runBulk('dismiss', selectedShadowItems)
              }}
              bulkProgress={bulkProgress}
              bulkNotice={bulkNotice}
              checkingAcceptIds={checkingAcceptIds}
              acceptingId={acceptingId}
              isAcceptPending={acceptMutation.isPending}
              acceptPendingId={acceptMutation.isPending ? (acceptMutation.variables?.id ?? null) : null}
              dismissPendingId={dismissMutation.isPending ? (dismissMutation.variables ?? null) : null}
              eventTypes={eventTypes}
              selectedEventType={selectedEventType}
              rowError={rowError}
              canWrite={canWrite}
              selectedShadow={selectedShadow}
              onAccept={handleAccept}
              onDismiss={(id) => {
                setAcceptingId(null)
                dismissMutation.mutate(id)
              }}
              onSelectEventType={(id, value) =>
                setSelectedEventType((prev) => ({ ...prev, [id]: value }))
              }
              onConfirmAccept={(item, eventTypeId) => {
                setAcceptingId(null)
                void acceptWithCheck(item, eventTypeId)
              }}
              onCancelAccept={() => setAcceptingId(null)}
              onToggleSelect={toggleShadowSelection}
            />

            {/* Missing events (the API calls them dead events) */}
            <MissingEventsPanel
              slug={slug}
              dead={dead}
              allDeadItems={deadState.allDeadItems}
              deadItems={deadState.deadItems}
              shownDeadItems={deadState.shownDeadItems}
              deadPlaceholders={deadState.deadPlaceholders}
              deadTypesDiffer={deadState.deadTypesDiffer}
              grouped={deadState.grouped}
              groupByType={groupByType}
              onGroupByTypeChange={(checked) => {
                setGroupByType(checked)
                deadState.resetPage()
              }}
              onShowMore={deadState.showMore}
              onArchive={() => {
                void deadState.handleArchive()
              }}
              canWrite={canWrite}
              canArchive={canArchive}
              onFeatureBranch={onFeatureBranch}
              hasDeadSelection={deadState.hasDeadSelection}
              selectedDeadIdsCount={deadState.selectedDeadIds.length}
              selectedDead={deadState.selectedDead}
              allDeadSelected={deadState.allDeadSelected}
              someDeadSelected={deadState.someDeadSelected}
              archivePending={deadState.archivePending}
              archiveNotice={deadState.archiveNotice}
              deadError={deadState.deadError}
              isError={deadState.deadQuery.isError}
              error={deadState.deadQuery.error}
              isLoading={deadState.deadQuery.isLoading}
              onRetry={() => {
                void deadState.deadQuery.refetch()
              }}
              searchTrimmed={search.trim()}
              onToggleSelectAll={() => deadState.toggleSelectAllDead(!deadState.someDeadSelected)}
              onToggleSelect={deadState.toggleDeadSelection}
            />
          </div>
        </>
      )}
    </PageContainer>
  )
}
