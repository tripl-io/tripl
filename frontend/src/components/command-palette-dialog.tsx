import {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query'
import { Command } from 'cmdk'
import { Search, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { aiApi, type AiAskResponse } from '@/api/ai'
import { eventTypesApi } from '@/api/eventTypes'
import { planBranchesApi } from '@/api/planBranches'
import { searchApi } from '@/api/search'
import { ActiveProjectContext } from '@/components/active-project-context'
import { useAuth } from '@/components/auth-context'
import { useCommandPalette } from '@/components/command-palette-context'
import { useTheme } from '@/components/theme-provider'
import { withActiveOrg } from '@/lib/navigation'
import { useRequestScope } from '@/hooks/useRequestScope'
import { useBranchContext, useBranchLinkProps } from '@/hooks/useBranch'
import { requestPageLeave } from '@/hooks/useUnsavedChangesGuard'
import { useAiStatus } from '@/hooks/useAiStatus'
import { SEARCH_DEBOUNCE_MS, useDebouncedValue } from '@/hooks/useDebouncedValue'
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog'
import { Kbd } from '@/components/primitives/kbd'
import {
  commandPaletteLexicalSearchKey,
  commandPaletteSearchKey,
  eventTypesKey,
  planBranchesKey,
  projectsQueryOptions,
} from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { canWriteProject, isPlatformAdmin as isPlatformAdminUser, useIsOwner } from '@/lib/permissions'
import { usePublicDemo } from '@/lib/deploymentMode'
import {
  groupSearchResults,
  isSearchRefinement,
  paletteValue,
  type KnowledgeState,
} from './command-palette-parts/paletteSearch'
import { buildPaletteMenuGroups } from './command-palette-parts/paletteMenuGroups'
import {
  Group,
  Item,
  PaletteAiAnswer,
  PaletteKnowledgeResults,
  StaticGroups,
} from './command-palette-parts/PaletteResults'

/**
 * The command palette dialog itself: cmdk, the knowledge search, the AI ask
 * and every static destination. Its own chunk, loaded on the first Ctrl+K or
 * trigger hover — the shell keeps only the shortcut and the open state
 * (command-palette.tsx), so no page load pays for a dialog most sessions
 * never open (#194).
 */
export default function CommandPalette({
  onRestoreFocus,
  onNavigate,
}: {
  onRestoreFocus: () => void
  /** Called when a command closes the palette by navigating. */
  onNavigate: () => void
}) {
  const { open, setOpen } = useCommandPalette()
  const { resolvedTheme, setTheme } = useTheme()
  const navigate = useNavigate()
  const location = useLocation()
  const auth = useAuth()
  const { slug: routeSlug } = useParams()
  const { branchId, setBranchId } = useBranchContext()
  const branchLink = useBranchLinkProps()
  const [query, setQuery] = useState('')
  const debouncedQuery = useDebouncedValue(query.trim(), SEARCH_DEBOUNCE_MS)
  const [aiQuestion, setAiQuestion] = useState<string | null>(null)
  const [aiResult, setAiResult] = useState<AiAskResponse | null>(null)
  const aiBackRef = useRef<HTMLButtonElement | null>(null)

  // Every close starts the next open fresh. Radix reports only Esc and outside
  // clicks through `onOpenChange`; running a command, following an AI source or
  // pressing Ctrl+K again closes through the context directly, and the palette
  // itself stays mounted — so the next Ctrl+K reopened on the previous AI
  // answer, with no search input. Adjusted during render, like the
  // held search rows below, so no frame shows the old state.
  const [wasOpen, setWasOpen] = useState(open)
  if (wasOpen !== open) {
    setWasOpen(open)
    if (!open) {
      setQuery('')
    }
  }

  const projectsQuery = useQuery({ ...projectsQueryOptions(), enabled: open })
  const projects = projectsQuery.data ?? []
  // The project the shell resolved for this address first: the list may not
  // have landed yet, or may not show a project a deep link opened.
  const shellProject = useContext(ActiveProjectContext)
  const activeProject =
    (shellProject && shellProject.slug === routeSlug ? shellProject : null)
    ?? projects.find(p => p.slug === routeSlug)
    ?? null

  const eventTypesQuery = useQuery({
    queryKey: eventTypesKey(activeProject?.slug, branchId),
    queryFn: () => eventTypesApi.list(activeProject!.slug, branchId),
    enabled: open && !!activeProject,
    staleTime: 60_000,
  })
  const eventTypes = eventTypesQuery.data ?? []

  // The branch list the sidebar's switcher already loads for this project.
  // Read from the cache only (no request of the palette's own): the switcher
  // keeps it fresh, and without it the palette falls back to the branches page.
  const branchesQuery = useQuery({
    queryKey: planBranchesKey(activeProject?.slug),
    queryFn: () => planBranchesApi.list(activeProject!.slug),
    enabled: false,
  })

  // Only the project in the address. Outside one (/workspace, a 404) this used
  // to fall back to projects[0], so knowledge results and AI answers came from
  // whichever project sorted first, under a heading that named none.
  const searchSlug = activeProject?.slug ?? null
  const searchEnabled = open && !!searchSlug && debouncedQuery.length >= 2
  // Two answers per query, cheapest first. On production the
  // full search took 0.5–1.8 s and every millisecond past the lexical SQL was
  // the embedding round trip; a palette is typed into, and a list that lands
  // in ~150 ms is one the reader keeps typing against. So the keyword-only
  // answer is asked for alongside the full one and shown until the full one
  // — the same rows re-ranked, plus the semantic matches — replaces it.
  const lexicalQuery = useQuery({
    queryKey: commandPaletteLexicalSearchKey(searchSlug, debouncedQuery),
    // Every debounce boundary supersedes the previous key; the signal cancels
    // the superseded request instead of letting it queue on the backend.
    queryFn: ({ signal }) =>
      searchApi.search(
        searchSlug!,
        { q: debouncedQuery, limit: 12, semantic: false, group_variants: true },
        null,
        signal,
      ),
    enabled: searchEnabled,
    staleTime: 30_000,
  })
  const searchQuery = useQuery({
    meta: SILENT_ERROR_META,
    queryKey: commandPaletteSearchKey(searchSlug, debouncedQuery),
    queryFn: ({ signal }) =>
      searchApi.search(
        searchSlug!,
        { q: debouncedQuery, limit: 12, group_variants: true },
        null,
        signal,
      ),
    enabled: searchEnabled,
    staleTime: 30_000,
    // The key carries the DEBOUNCED text, so every 200ms boundary mints a new
    // key whose `data` starts undefined. Without a placeholder the rows already
    // on screen were thrown away mid-word and the list fell back to a single
    // "Searching." line for the length of the round trip — measured at >2.2s,
    // which is long enough that a reader concludes nothing matched and hits
    // Escape. Same treatment as the audit table's paging query.
    placeholderData: keepPreviousData,
  })
  // Which query the rows on screen answer, or '' when this session has none.
  // React Query's observer keeps its last defined data for its own lifetime, and
  // that is the PAGE's lifetime here: CommandPaletteProvider mounts the palette
  // permanently and only the Dialog unmounts. So `placeholderData` above hands
  // the same rows back to every later query, including a session that has typed
  // something unrelated — the previous search's results, dimmed under "Updating
  // results…" and still the rows Enter acts on, above an input reading nothing
  // like them.
  const [heldQuery, setHeldQuery] = useState('')
  // Dropping below the two-character floor abandons the search, whichever way it
  // happened — clearing the input, Esc, or running a command. Adjusted during
  // render rather than in an effect: an effect would leave one painted frame in
  // which stale rows are still presented as answering the new input.
  //
  // "Settled" means the rows answer the DEBOUNCED text: the full answer once it
  // is no longer a placeholder, or the lexical one (which carries no
  // placeholder, so success alone means this key).
  const fullSettled = searchQuery.isSuccess && !searchQuery.isPlaceholderData
  const lexicalSettled = lexicalQuery.isSuccess
  const settledQuery =
    query.trim().length < 2 ? '' : fullSettled || lexicalSettled ? debouncedQuery : heldQuery
  if (settledQuery !== heldQuery) setHeldQuery(settledQuery)

  const searchResults = useMemo(() => {
    if (fullSettled) return searchQuery.data?.items ?? []
    if (lexicalSettled) return lexicalQuery.data?.items ?? []
    return !searchQuery.isPlaceholderData || isSearchRefinement(heldQuery, debouncedQuery)
      ? searchQuery.data?.items ?? []
      : []
  }, [
    fullSettled,
    lexicalSettled,
    searchQuery.data,
    lexicalQuery.data,
    searchQuery.isPlaceholderData,
    heldQuery,
    debouncedQuery,
  ])
  const searchGroups = useMemo(() => groupSearchResults(searchResults), [searchResults])

  const aiEnabled = useAiStatus(searchSlug)

  const askMutation = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (question: string) =>
      aiApi.ask(searchSlug!, question, branchId),
  })

  // An answer is only for the question, project and branch it was asked about.
  const aiScope = JSON.stringify([open, searchSlug, branchId])
  const { begin: beginAsk, cancel: cancelAsk } = useRequestScope(aiScope)
  const [seenAiScope, setSeenAiScope] = useState(aiScope)
  if (seenAiScope !== aiScope) {
    setSeenAiScope(aiScope)
    setAiQuestion(null)
    setAiResult(null)
  }

  // `mutate` is stable for the observer's lifetime, unlike the mutation
  // result object, and the mutationFn reads slug/branch at call time.
  const askAi = askMutation.mutate
  const handleAskAi = useCallback(
    (question: string) => {
      setAiQuestion(question)
      setAiResult(null)
      const ticket = beginAsk()
      askAi(question, {
        onSuccess: data => {
          if (ticket.isCurrent()) setAiResult(data)
        },
      })
    },
    [askAi, beginAsk],
  )

  const handleBackFromAi = useCallback(() => {
    setAiQuestion(null)
    setAiResult(null)
    cancelAsk()
    askMutation.reset()
  }, [askMutation, cancelAsk])

  // The search input unmounts in AI mode, which left focus on the dialog body.
  // Hand it to the way back; leaving AI mode remounts the input,
  // which focuses itself.
  useEffect(() => {
    if (aiQuestion) aiBackRef.current?.focus()
  }, [aiQuestion])

  const runCommand = useCallback(
    (action: () => void) => {
      setQuery('')
      setOpen(false)
      action()
    },
    [setOpen],
  )

  // Tells the provider the close is a navigation, so the focus restore below
  // lands on the new page's content rather than the opener.
  const goTo = useCallback(
    (path: string) =>
      runCommand(() => {
        onNavigate()
        navigate(path)
      }),
    [navigate, onNavigate, runCommand],
  )

  // Knowledge results and AI sources arrive with a bare `route_path`, but the
  // rows they name were searched on the ACTIVE branch. Landing on the plain
  // path leaves the branch out of the URL, so the address the reader then
  // copies opens a 404 in a fresh session — the event only exists on that
  // branch. Only `to` is used: the palette never leaves the
  // branch it searched in, so a link to main has nothing to switch.
  const goToResult = useCallback(
    (routePath: string) => goTo(branchLink(withActiveOrg(routePath), branchId).to),
    [branchId, branchLink, goTo],
  )

  const showAskAiAction = aiEnabled && searchSlug && debouncedQuery.length >= 8

  // The role in the organization on screen, read from the memberships:
  // `user.role` is the default organization's wherever ActiveOrgProvider
  // has not rewritten it.
  const isOwner = useIsOwner()
  const isPlatformAdmin = isPlatformAdminUser(auth.user)
  const publicDemo = usePublicDemo()
  // Read-only is a project matter (a viewer member), so the create actions ask
  // about the palette's own resolved project, which may come from the projects
  // list when the shell's context names no project yet.
  const canEdit = canWriteProject(auth.user, activeProject)

  // Switching branch swaps the data under the page without a navigation, so
  // it asks the page's unsaved-changes guard first and says the switch out
  // loud — the same as the sidebar's branch switcher.
  const switchBranch = (targetId: string | null, targetName: string) =>
    runCommand(() =>
      requestPageLeave(() => {
        setBranchId(targetId)
        toast(
          targetId
            ? `Switched to ${targetName} — edits stay on this branch until it merges`
            : 'Switched to main — edits now change the live plan',
          { id: 'branch-switched' },
        )
      }),
    )

  const { menuGroups, accountGroups } = buildPaletteMenuGroups({
    query,
    projects,
    activeProject,
    eventTypes,
    branchList: branchesQuery.data?.items,
    branchId,
    routeSlug,
    pathname: location.pathname,
    isOwner,
    isPlatformAdmin,
    publicDemo,
    canEdit,
    resolvedTheme,
    goTo,
    runCommand,
    onSwitchBranch: switchBranch,
    onToggleTheme: () => runCommand(() => setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')),
    onSignOut: () => runCommand(() => void auth.logout()),
  })

  // Derived from the LIVE query, not the debounced one. A search is already
  // coming during the 200ms debounce window, and calling that window "no search
  // running" is what made the empty line flash on every query whose first
  // characters miss the static rows — those rows narrow against the live query,
  // so they are gone before the request is even sent.
  const knowledgeState: KnowledgeState = !searchSlug || query.trim().length < 2
    ? 'off'
    : query.trim() !== debouncedQuery || (searchQuery.isFetching && !lexicalSettled)
      ? 'searching'
      : searchQuery.isError && !lexicalSettled
        ? 'error'
        : searchResults.length > 0
          ? 'results'
          : 'empty'

  // The list's single "we found you nothing" line, decided in one place. It is
  // reachable only while the knowledge section is absent, so it can never stack
  // with that section's own empty line — the defect where a query matching no
  // static row and returning no results rendered "No matches." AND
  // "No knowledge matches." together.
  const showNoMatches =
    knowledgeState === 'off' &&
    menuGroups.length === 0 &&
    accountGroups.length === 0 &&
    !showAskAiAction
  // Outside a project there is no catalog to search; say so instead of
  // quietly searching one the reader did not pick.
  const showOpenProjectHint = !searchSlug && query.trim().length >= 2

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent
        showCloseButton={false}
        // Anchored near the top, not centred: centring moved the input ~180px
        // every time the result count changed, and the eye lost the caret
        // (#238).
        className="top-[12vh] translate-y-0 overflow-hidden p-0 sm:max-w-[640px] gap-0"
        // Take over Radix's focus restore: it aims at whatever was focused when
        // the dialog mounted, which for a global Ctrl+K is usually <body>.
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          onRestoreFocus()
        }}
        // In AI mode Esc means "back to search", as the key hint beside the
        // back button says; it used to close the whole palette.
        onEscapeKeyDown={(event) => {
          if (!aiQuestion) return
          event.preventDefault()
          handleBackFromAi()
        }}
      >
        <DialogTitle className="sr-only">Command palette</DialogTitle>
        <Command
          label="Command palette"
          // Off, always. cmdk's filter is also a SORT — it re-appends every
          // rendered item in commandScore order on each keystroke — so leaving it
          // on discarded the backend's relevance ranking before anyone saw it.
          // The static groups do their own filtering below; the
          // knowledge results are ranked and filtered server-side and must reach
          // the DOM untouched.
          shouldFilter={false}
          className="flex max-h-[480px] w-full min-w-0 flex-col"
        >
          <div
            className="flex items-center gap-2 border-b px-3.5 py-3 border-border-subtle"
          >
            {aiQuestion ? (
              <>
                <Sparkles className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" />
                <span className="flex-1 truncate text-body text-fg">{aiQuestion}</span>
                <button
                  ref={aiBackRef}
                  type="button"
                  onClick={handleBackFromAi}
                  aria-keyshortcuts="Escape"
                  className="shrink-0 rounded-sm px-1.5 py-0.5 text-caption hover:bg-[var(--surface-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] text-fg-tertiary"
                >
                  ← Back to search
                </button>
                <Kbd>esc</Kbd>
              </>
            ) : (
              <>
                <Search className="h-3.5 w-3.5 text-fg-tertiary" />
                <Command.Input
                  // eslint-disable-next-line jsx-a11y/no-autofocus -- command palette search: focus on explicit ⌘K invocation is expected UX
                  autoFocus
                  value={query}
                  onValueChange={setQuery}
                  placeholder="Search projects, event types, events…"
                  className="flex-1 bg-transparent text-body outline-none placeholder:text-[var(--fg-subtle)]"
                />
                <Kbd>esc</Kbd>
              </>
            )}
          </div>

          {aiQuestion ? (
            <PaletteAiAnswer
              isPending={askMutation.isPending}
              isError={askMutation.isError}
              error={askMutation.error}
              aiResult={aiResult}
              onGoToResult={goToResult}
            />
          ) : (
          <Command.List className="flex-1 overflow-y-auto py-1.5">
            {/* A plain div, deliberately NOT `Command.Empty`. cmdk's version
                renders on `filtered.count === 0`, and with `shouldFilter={false}`
                that count is just the number of REGISTERED items — which counts
                neither the "Searching knowledge…" group nor the failed-search
                line, since both hold a plain div and register nothing. So it
                reported "empty" while the user was looking at a spinner, and
                stacked underneath the knowledge section's own empty line.
                `showNoMatches` answers the question once, above. */}
            {showNoMatches && (
              <div className="px-3.5 py-8 text-center text-body-sm text-fg-tertiary">
                No matches.
              </div>
            )}
            {showOpenProjectHint && (
              <div className="px-3.5 py-2 text-caption text-fg-tertiary">
                Open a project to search its tracking plan and ask AI.
              </div>
            )}

            <StaticGroups groups={menuGroups} />

            {knowledgeState !== 'off' && (
              <PaletteKnowledgeResults
                knowledgeState={knowledgeState}
                menuGroupsCount={menuGroups.length}
                debouncedQuery={debouncedQuery}
                aiEnabled={aiEnabled}
                searchGroups={searchGroups}
                eventTypes={eventTypes}
                onGoToResult={goToResult}
              />
            )}

            <StaticGroups groups={accountGroups} />

            {showAskAiAction && (
              // Deliberately NOT run through `matchesQuery`. This row is the
              // query, so matching it against the query is either a tautology or,
              // during the debounce window, false — the label still quotes the
              // previous `debouncedQuery` while `query` has moved on, so the offer
              // would blink out mid-word on every keystroke. `showAskAiAction` is
              // already its visibility rule.
              <Group heading="AI">
                <Item
                  value={paletteValue.ai()}
                  onSelect={() => handleAskAi(debouncedQuery)}
                  icon={Sparkles}
                  label={`Ask AI: “${debouncedQuery}”`}
                />
              </Group>
            )}
          </Command.List>
          )}
        </Command>
      </DialogContent>
    </Dialog>
  )
}
