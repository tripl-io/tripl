import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { eventsApi } from '@/api/events'
import { eventTypeOwnersApi } from '@/api/eventTypeOwners'
import { eventTypesApi } from '@/api/eventTypes'
import { subscriptionsApi } from '@/api/notifications'
import { Chip } from '@/components/primitives/chip'
import { Dot } from '@/components/primitives/dot'
import { ErrorState } from '@/components/error-state'
import { RefreshFailedNotice } from '@/components/states'
import { Panel } from '@/components/settings/kit'
import { Skeleton } from '@/components/ui/skeleton'
import { formatNumber } from '@/lib/format'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'
import { PanelLink } from './OverviewPanelLink'
import {
  eventTypesKey,
  overviewMineKey,
  projectEventTypeOwnersKey,
} from '@/lib/queryKeys'
import type { MonitoringSignal } from '@/types'

/**
 * Events asked for per list: the list endpoint's own default page, so an
 * owned event with open signals is not cut off by catalog order before the
 * sort puts it first. The block shows at most MINE_ROWS of them.
 */
const MINE_FETCH = 200
const MINE_ROWS = 8

interface MineEntry {
  kind: 'event' | 'event_type'
  id: string
  name: string
  owner: boolean
  watching: boolean
  openSignals: number
}

/**
 * Folds the four lists (events I own, events I watch, event types I own,
 * event types I watch) into one entry per thing, with its open signals
 * counted from the signals Home already holds. Things with open signals
 * come first, so the block leads with what needs a look.
 */
function buildMineEntries({
  ownedEvents,
  watchedEvents,
  ownedEventTypeIds,
  watchedEventTypeIds,
  eventTypeNames,
  signals,
}: {
  ownedEvents: { id: string; name: string }[]
  watchedEvents: { id: string; name: string }[]
  ownedEventTypeIds: string[]
  watchedEventTypeIds: string[]
  eventTypeNames: Map<string, string>
  signals: MonitoringSignal[]
}): MineEntry[] {
  const entries = new Map<string, MineEntry>()
  const add = (kind: MineEntry['kind'], id: string, name: string, role: 'owner' | 'watching') => {
    const key = `${kind}:${id}`
    const existing = entries.get(key)
    const base = existing ?? { kind, id, name, owner: false, watching: false, openSignals: 0 }
    entries.set(key, { ...base, [role]: true })
  }
  for (const event of ownedEvents) add('event', event.id, event.name, 'owner')
  for (const event of watchedEvents) add('event', event.id, event.name, 'watching')
  for (const id of ownedEventTypeIds) {
    const name = eventTypeNames.get(id)
    if (name) add('event_type', id, name, 'owner')
  }
  for (const id of watchedEventTypeIds) {
    const name = eventTypeNames.get(id)
    if (name) add('event_type', id, name, 'watching')
  }
  return [...entries.values()]
    .map((entry) => ({
      ...entry,
      openSignals: signals.filter((signal) =>
        entry.kind === 'event'
          ? signal.event_id === entry.id
          : signal.event_type_id === entry.id,
      ).length,
    }))
    .sort((a, b) => b.openSignals - a.openSignals || a.name.localeCompare(b.name))
}

/**
 * "Mine" on Home: the events and event types the reader owns or watches,
 * each with its open signals. At most five requests whatever the size of
 * the list, never one per row; the event-type names come from the list the
 * app already caches, asked for only when an event type is in the block.
 */
export function OverviewMine({
  slug,
  userId,
  signals,
}: {
  slug: string
  userId: string
  signals: MonitoringSignal[]
}) {
  const org = currentOrgSlug()
  const ownedQuery = useQuery({
    queryKey: overviewMineKey(slug, userId, 'owned-events'),
    queryFn: ({ signal }) => eventsApi.list(slug, { owner: 'me', limit: MINE_FETCH }, null, signal),
    staleTime: 60_000,
  })
  const watchedQuery = useQuery({
    queryKey: overviewMineKey(slug, userId, 'watched-events'),
    queryFn: ({ signal }) => eventsApi.list(slug, { watched: true, limit: MINE_FETCH }, null, signal),
    staleTime: 60_000,
  })
  const watchedTypesQuery = useQuery({
    queryKey: overviewMineKey(slug, userId, 'watched-event-types'),
    queryFn: ({ signal }) => subscriptionsApi.listWatching(slug, 'event_type', signal),
    staleTime: 60_000,
  })
  const typeOwnersQuery = useQuery({
    queryKey: projectEventTypeOwnersKey(slug),
    queryFn: () => eventTypeOwnersApi.listForProject(slug),
    staleTime: 60_000,
  })
  const ownedEventTypeIds = (typeOwnersQuery.data ?? [])
    .filter((owner) => owner.user_id === userId)
    .map((owner) => owner.event_type_id)
  const watchedEventTypeIds = (watchedTypesQuery.data ?? []).map((sub) => sub.entity_id)
  // Names for the event types only when there are some to name.
  const needsTypeNames = ownedEventTypeIds.length + watchedEventTypeIds.length > 0
  const eventTypesQuery = useQuery({
    queryKey: eventTypesKey(slug, null),
    queryFn: () => eventTypesApi.list(slug, null),
    enabled: needsTypeNames,
    staleTime: 60_000,
  })

  const queries = [ownedQuery, watchedQuery, watchedTypesQuery, typeOwnersQuery]
  const pending =
    queries.some((query) => query.isPending) || (needsTypeNames && eventTypesQuery.isPending)
  // Only a list that never loaded is missing from the block; one that failed to
  // refresh keeps its rows.
  const allQueries = [...queries, eventTypesQuery]
  const unloaded = allQueries.filter((query) => query.isLoadingError)
  const failed = unloaded.length > 0
  const entries = buildMineEntries({
    ownedEvents: ownedQuery.data?.items ?? [],
    watchedEvents: watchedQuery.data?.items ?? [],
    ownedEventTypeIds,
    watchedEventTypeIds,
    eventTypeNames: new Map((eventTypesQuery.data ?? []).map((type) => [type.id, type.name])),
    signals,
  })
  const ownedTotal = ownedQuery.data?.total ?? 0

  // Nothing owned or watched: one line, not a panel of chrome around a hint.
  if (!failed && !pending && entries.length === 0) {
    return (
      <p className="py-1 text-body-sm text-fg-tertiary">
        <span className="font-semibold text-fg">Mine</span>
        {' · '}Nothing yet. Watch an event or an event type, or become its owner, and it shows up
        here with its open signals.
      </p>
    )
  }

  // Loading takes the height of the one-line empty state, the likeliest answer,
  // so the page does not jump when it resolves.
  if (!failed && pending && entries.length === 0) {
    return (
      <div className="py-1" role="status" aria-label="Loading Mine">
        <Skeleton className="h-5 w-2/3" />
      </div>
    )
  }

  return (
    <Panel
      title="Mine"
      subtitle="Events and event types you own or watch, with their open signals."
      right={
        ownedTotal > 0 ? (
          <PanelLink to={projectPath(org, slug, '/events?owner=me')}>
            {`Owned events (${formatNumber(ownedTotal)})`}
          </PanelLink>
        ) : undefined
      }
    >
      <div className="p-4">
        <RefreshFailedNotice queries={allQueries} what="what you own or watch" className="mb-3" />
        {failed && (
          <ErrorState
            compact
            headingLevel={3}
            title="Could not load all of what you own or watch"
            error={unloaded[0]?.error}
            onRetry={() => unloaded.forEach((query) => void query.refetch())}
          />
        )}
        {entries.length > 0 && (
          <ul className="divide-y border-border-subtle" aria-label="Mine">
            {entries.slice(0, MINE_ROWS).map((entry) => (
              <li key={`${entry.kind}:${entry.id}`}>
                <Link
                  to={projectPath(
                    org,
                    slug,
                    entry.kind === 'event' ? `/events/all/${entry.id}` : `/event-types/${entry.id}`,
                  )}
                  className="flex min-h-(--row-h) items-center gap-2 py-1 no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit"
                >
                  <Dot tone={entry.openSignals > 0 ? 'danger' : 'success'} size={7} />
                  <span className="flex-1 truncate text-body-sm font-medium" title={entry.name}>
                    {entry.name}
                  </span>
                  <span className="hidden shrink-0 text-caption sm:inline text-fg-tertiary">
                    {entry.kind === 'event' ? 'Event' : 'Event type'}
                    {' · '}
                    {entry.owner ? 'owner' : 'watching'}
                  </span>
                  {entry.openSignals > 0 ? (
                    <Chip tone="danger">
                      {countOf(entry.openSignals, 'open signal', 'open signals')}
                    </Chip>
                  ) : (
                    <span className="shrink-0 text-caption text-fg-tertiary">No open signals</span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Panel>
  )
}
