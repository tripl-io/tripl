import type { ReactNode } from 'react'
import { Command } from 'cmdk'
import { Loader2 } from 'lucide-react'
import type { AiAskResponse } from '@/api/ai'
import { PALETTE_ITEM_CLASS } from '@/components/palette-item'
import { SearchVariantCount, SearchVariantRows } from '@/components/search-variants'
import { Chip } from '@/components/primitives/chip'
import { eventNameLabel } from '@/lib/eventName'
import type { SearchEntityType, SearchResult } from '@/types'
import {
  paletteValue,
  SEARCH_TYPE_META,
  STALE_RESULT_OPACITY,
  type KnowledgeState,
  type PaletteGroup,
  type PaletteRow,
} from './paletteSearch'

export function PaletteAiAnswer({
  isPending,
  isError,
  error,
  aiResult,
  onGoToResult,
}: {
  isPending: boolean
  isError: boolean
  error: unknown
  aiResult: AiAskResponse | null
  onGoToResult: (routePath: string) => void
}) {
  return (
    <div className="flex-1 overflow-y-auto py-2 px-3.5" aria-live="polite">
      {isPending && (
        <div className="flex items-center gap-2 py-2 text-body-sm text-fg-tertiary">
          <Loader2 className="h-3 w-3 animate-spin" />
          Asking AI…
        </div>
      )}
      {isError && (
        <p className="py-2 text-body-sm text-destructive">
          Error: {error instanceof Error ? error.message : 'Something went wrong'}
        </p>
      )}
      {aiResult && (
        <div className="space-y-3">
          <p className="whitespace-pre-wrap text-body-sm leading-relaxed text-fg">
            {aiResult.answer}
          </p>
          {aiResult.sources.length > 0 && (
            <div className="space-y-1">
              <p className="micro-label text-fg-tertiary">
                Sources
              </p>
              {aiResult.sources.map((source, index) => (
                <button
                  key={index}
                  type="button"
                  onClick={() => onGoToResult(source.route_path)}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-body-sm hover:bg-[var(--surface-hover)] text-fg"
                >
                  <span className="shrink-0 text-micro tabular-nums text-fg-tertiary">
                    [{index + 1}]
                  </span>
                  <span className="flex-1 truncate">{source.title}</span>
                  <span className="shrink-0 text-micro text-fg-tertiary">
                    {source.entity_type}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export function PaletteKnowledgeResults({
  knowledgeState,
  menuGroupsCount,
  debouncedQuery,
  aiEnabled,
  searchGroups,
  eventTypes,
  onGoToResult,
}: {
  knowledgeState: Exclude<KnowledgeState, 'off'>
  menuGroupsCount: number
  debouncedQuery: string
  aiEnabled: boolean
  searchGroups: Array<[SearchEntityType, SearchResult[]]>
  eventTypes: Array<{ display_name: string; color?: string }>
  onGoToResult: (routePath: string) => void
}) {
  return (
    <>
      {/* All three status groups hold a plain div and register no cmdk
          item. Before this commit that made them dead on arrival: with
          the client filter on, a `Command.Group` with no MATCHING item
          was hidden, and a query is the only way to reach any of these
          branches — so nobody had seen a spinner or a "no knowledge
          matches" line in the palette. With the filter off cmdk never
          hides a group, and they render for the first time. */}
      {knowledgeState === 'error' ? (
        // Says the request failed, and never "nothing found". An empty
        // `items` array is what a failed request and an empty knowledge
        // base used to have in common (`data?.items ?? []`), so the
        // palette reported an outage as a fact about the user's data.
        <Group heading="Search results">
          <div
            className="px-3.5 py-2 text-caption text-destructive"
          >
            Search failed. Results may be missing — try again.
          </div>
        </Group>
      ) : knowledgeState === 'empty' ? (
        // "Search results", not "Knowledge matching …": the heading
        // style uppercases, so the query was SHOUTED back, and
        // "knowledge" is our word, not the reader's (#238).
        // The query sits in the line, in its own case.
        <Group heading="Search results">
          <div
            className="px-3.5 py-2 text-caption text-fg-tertiary"
          >
            {menuGroupsCount === 0 ? (
              <>
                No results for “{debouncedQuery}”. Try an event, metric or page name
                {aiEnabled ? ', or ask AI.' : '.'}
              </>
            ) : (
              <>No events, metrics or fields match “{debouncedQuery}”.</>
            )}
          </div>
        </Group>
      ) : searchGroups.length === 0 ? (
        // Only reachable while searching with nothing this session may
        // keep — its first query, or the first after the input was
        // cleared. Once there are rows, the branch below keeps them
        // and says so, rather than emptying the dialog for the length
        // of the round trip.
        <Group heading="Searching…">
          <div
            className="px-3.5 py-2 text-caption text-fg-tertiary"
          >
            Searching.
          </div>
        </Group>
      ) : (
        // Rendered exactly as received: no `.filter`, no `.sort` and no
        // `matchesQuery` within each entity-type bucket — these rows
        // were already matched and ranked by the search service, and
        // second-guessing that here is the defect this commit removes.
        // What bucketing costs ACROSS buckets is spelled
        // out on `groupSearchResults`.
        //
        // While the next search is in flight these are the PREVIOUS
        // query's rows (`placeholderData` above), dimmed under an
        // in-flight line: the list narrows instead of blinking empty,
        // and cmdk keeps its selection. They stay selectable on
        // purpose — Enter goes to what the reader can see.
        <div
          aria-busy={knowledgeState === 'searching'}
          style={
            knowledgeState === 'searching' ? { opacity: STALE_RESULT_OPACITY } : undefined
          }
        >
          {searchGroups.map(([entityType, results]) => {
            const meta = SEARCH_TYPE_META[entityType]
            return (
              <Group key={entityType} heading={meta.heading}>
                {results.map(result => {
                  const isEvent = result.entity_type === 'event'
                  const eventType = isEvent
                    ? eventTypes.find(item => item.display_name === result.subtitle)
                    : undefined
                  // Scoped to events on purpose: an
                  // event's search title is its stored name and the
                  // catalog holds blank ones, so the row rendered as
                  // an icon and nothing else. Every other entity's
                  // title is a display_name, a #tag, a ${variable} or
                  // a scan-config name — non-empty by schema, so
                  // "(unnamed event)" on one of those would be a lie.
                  const label = isEvent ? eventNameLabel(result.title) : result.title
                  const group = result.variant_group
                  const row = (
                    <Item
                      key={result.id}
                      value={paletteValue.search(result.id)}
                      onSelect={() => onGoToResult(result.route_path)}
                      icon={meta.icon}
                      iconColor={eventType?.color}
                      label={label}
                      variants={group?.variants.length}
                      hint={result.subtitle || undefined}
                      description={result.description || result.snippet || undefined}
                      semantic={result.semantic_used}
                    />
                  )
                  if (!group) return row
                  // Folded server-side (#238). Keyed by the
                  // group, so an expanded group stays open when the
                  // full answer replaces the keyword-only one.
                  return (
                    <SearchVariantRows
                      key={group.key}
                      group={group}
                      representative={row}
                      toggleValue={paletteValue.variants(group.key)}
                      renderVariant={variant => (
                        <Item
                          key={variant.id}
                          value={paletteValue.search(variant.id)}
                          onSelect={() => onGoToResult(variant.route_path)}
                          icon={meta.icon}
                          iconColor={eventType?.color}
                          label={eventNameLabel(variant.title)}
                          hint={variant.value || undefined}
                        />
                      )}
                    />
                  )
                })}
              </Group>
            )
          })}
          {knowledgeState === 'searching' && (
            <div
              className="flex items-center gap-2 px-3.5 py-2 text-caption text-fg-tertiary"
            >
              <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
              Updating results…
            </div>
          )}
        </div>
      )}
    </>
  )
}

export function Group({ heading, children }: { heading: string; children: ReactNode }) {
  return (
    <Command.Group
      heading={heading}
      className="px-1.5 py-1 [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:pt-1.5 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:micro-label [&_[cmdk-group-heading]]:text-[var(--fg-faint)]"
    >
      {children}
    </Command.Group>
  )
}

/**
 * Renders already-narrowed groups. Every group it is handed has at least one
 * row, because `visibleStaticGroups` dropped the empty ones — see there for why
 * an empty group must not reach the DOM at all under `shouldFilter={false}`.
 */
export function StaticGroups({ groups }: { groups: PaletteGroup[] }) {
  return (
    <>
      {groups.map(group => (
        <Group key={group.heading} heading={group.heading}>
          {group.rows.map(row => (
            <Item key={row.value} {...row} />
          ))}
        </Group>
      ))}
    </>
  )
}

export function Item({
  value,
  onSelect,
  icon: Icon,
  iconColor,
  label,
  hint,
  description,
  semantic,
  active,
  variants,
}: PaletteRow & {
  description?: string
  semantic?: boolean
  /** Folded variants behind this search row (#238). */
  variants?: number
}) {
  // No "80%" badge (#238): the exact event and eight scan variants all
  // read 80%, so the list looked like duplicates, and the figure meant nothing
  // to a reader. The server's order already says which is best.
  return (
    <Command.Item
      value={value}
      onSelect={onSelect}
      className={PALETTE_ITEM_CLASS}
    >
      <Icon
        className="h-3.5 w-3.5 shrink-0 self-start mt-0.5"
        style={{ color: iconColor ?? 'var(--fg-subtle)' }}
      />
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="truncate">
          {label}
          {variants ? <SearchVariantCount count={variants} /> : null}
        </span>
        {description && (
          <span className="truncate text-micro text-fg-tertiary">
            {description}
          </span>
        )}
      </span>
      {/* The narrowed rule: the chip marks a row the keyword
          ranking did not surface, so a row whose name IS what you typed does
          not carry it. The old wording claimed every hybrid hit.
          Not "no keyword matched this": the keyword leg is a LIMIT-ed scan, so
          a weak match displaced from its window re-enters through the meaning
          leg and would wear that claim while containing the typed word. */}
      {semantic && (
        <Chip
          tone="neutral"
          size="xs"
          title="Found by meaning — the keyword ranking didn't surface this"
        >
          semantic
        </Chip>
      )}
      {active && (
        <span className="shrink-0 micro-label text-fg-tertiary">
          current
        </span>
      )}
      {hint && (
        <span
          className="mono hidden max-w-[40%] shrink-0 truncate text-micro sm:block text-fg-tertiary"
        >
          {hint}
        </span>
      )}
    </Command.Item>
  )
}
