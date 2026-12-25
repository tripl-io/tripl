import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, Plus, Shapes, Upload } from 'lucide-react'
import { Panel } from '@/components/settings/kit'
import { eventTypeOwnersApi } from '@/api/eventTypeOwners'
import { eventTypesApi } from '@/api/eventTypes'
import { requiredFieldCount } from '@/pages/events/utils'
import { useActiveBranchId } from '@/hooks/useBranch'
import type { EventTypeOwner } from '@/types'
import { DEFAULT_ENTITY_COLOR } from '@/types'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableHeader, TableRow } from '@/components/ui/table'
import { InfoTip } from '@/components/info-tip'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { Chip } from '@/components/primitives/chip'
import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { countOf } from '@/lib/plural'
import { getErrorMessage } from '@/lib/utils'
import { eventTypesKey, projectEventTypeOwnersKey } from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { useCanWriteProject } from '@/lib/permissions'
import { PlanCsvImportDialog } from './PlanCsvImportDialog'
import { ReadOnlyNotice } from '@/components/states'
import { AggregateHealthPopover } from '@/components/health/health-averages'
import { useEventTypesHealth } from './useEventTypesHealth'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { CreateEventTypeView } from './event-types-parts/CreateEventTypeView'
import { sensitiveFieldCount } from './event-types-parts/eventTypeHelpers'
import { ListRow, Td, Th } from './event-types-parts/EventTypeFormPrimitives'

export {
  ColorPicker,
  SaveFooter,
  SField,
  SInput,
  SSelect,
  STextarea,
} from './event-types-parts/EventTypeFormPrimitives'
export { FieldsEditor } from './event-types-parts/FieldsEditor'
export { OwnersEditor } from './event-types-parts/OwnersEditor'

// ─────────────────────────── Event types list ───────────────────────────

export function EventTypesTab({ slug }: { slug: string }) {
  const branchId = useActiveBranchId()
  const canWrite = useCanWriteProject()
  const [creating, setCreating] = useState(false)
  const [importing, setImporting] = useState(false)

  const typesQuery = useQuery({
    queryKey: eventTypesKey(slug, branchId),
    queryFn: () => eventTypesApi.list(slug, branchId),
    // Rendered in the panel below, with a retry.
    meta: SILENT_ERROR_META,
  })
  const eventTypes = typesQuery.data ?? []

  // Owners drive the list's Owner column and the derived merge Status (no
  // owners ⇒ anyone can merge ⇒ "ungated"; owners present ⇒ "gated"). Owners
  // are a main-plan fact keyed by MAIN's type ids. A branch lists its own
  // deep-copied ids, so asking for their owners was one 404 per type on every
  // visit in branch context, for a column the page then hid anyway.
  // The editor for owners is likewise main-only.
  //
  // One request for the whole project, grouped here: the list used to fire one
  // /owners request per type on every visit. The key is a prefix of
  // each type's own owners key, so an owner change invalidates both.
  const onMain = branchId === null
  const ownersQuery = useQuery({
    queryKey: projectEventTypeOwnersKey(slug),
    queryFn: () => eventTypeOwnersApi.listForProject(slug),
    enabled: onMain,
    // An unanswered owners request makes the Status cell say "—" rather than
    // guess, so a toast would only repeat it.
    meta: SILENT_ERROR_META,
  })
  // `undefined` = not known (still loading, or the request failed), which is
  // NOT the same as "no owners" and must not be rendered as "ungated". Once the
  // project's owners have answered, a type with no rows has none: [].
  const ownersByType = new Map<string, EventTypeOwner[] | undefined>()
  const projectOwners = ownersQuery.data
  eventTypes.forEach((et) => {
    ownersByType.set(
      et.id,
      projectOwners === undefined ? undefined : projectOwners.filter((o) => o.event_type_id === et.id),
    )
  })

  // Health (F15, #268) is a main-plan score: a branch gets no column, and
  // neither does a failed or empty answer (a column of dashes says nothing).
  const healthByType = useEventTypesHealth(slug, onMain)

  if (creating) {
    return <CreateEventTypeView slug={slug} branchId={branchId} onDone={() => setCreating(false)} />
  }

  const sorted = [...eventTypes].sort((a, b) => a.order - b.order)
  // Hide columns that are empty for every visible row — a wall of em-dashes
  // (no sensitive fields / no owners anywhere) is noise, not information.
  const showSensitive = sorted.some((et) => sensitiveFieldCount(et) > 0)
  const showOwner = sorted.some((et) => (ownersByType.get(et.id) ?? []).length > 0)
  // Owners live on main, so a branch cannot know whether a type is gated. The
  // column used to say "ungated" for every row there — wrong for exactly the
  // types whose owners will block this branch's merge.
  const showStatus = onMain
  // Every main type is answered, scored or not: show the column only when at
  // least one has a score.
  const showHealth =
    healthByType !== undefined && [...healthByType.values()].some((h) => h.score !== null)

  return (
    <PageContainer>
      {/* The shared page header: a real h1 under the Plan eyebrow, in
          place of an 18px h2 with a 14px description. */}
      <PageHeader
        eyebrow="Plan"
        title="Event types"
        description="Categories that group your events and define their shared fields, ownership and naming. Settings here apply to every event of that type."
        actions={
          canWrite && (
            <>
              <Button size="sm" variant="outline" onClick={() => setImporting(true)}>
                <Upload className="size-3.5" />
                Import CSV
              </Button>
              <Button size="sm" onClick={() => setCreating(true)}>
                <Plus className="size-3.5" />
                New type
              </Button>
            </>
          )
        }
      />
      {!canWrite && <ReadOnlyNotice />}
      {canWrite && (
        <PlanCsvImportDialog
          slug={slug}
          branchId={branchId}
          open={importing}
          onOpenChange={setImporting}
        />
      )}

      <Panel
        title="All types"
        subtitle={typesQuery.isPending ? 'Loading…' : countOf(sorted.length, 'type', 'types')}
      >
        {typesQuery.isError && typesQuery.data !== undefined && (
          // A failed REFRESH keeps the rows on screen: replacing them with an
          // error would unmount whatever is being edited.
          <p role="alert" className="px-4 py-2 text-body-sm text-destructive">
            Couldn't refresh event types: {getErrorMessage(typesQuery.error)}
          </p>
        )}
        {typesQuery.isPending ? (
          // A pending list is not an empty one: "No event types yet" used to
          // flash on every cold load and stay up on a 500.
          <div className="space-y-2 px-4 py-4" aria-busy="true" aria-label="Loading event types">
            {Array.from({ length: 3 }, (_, index) => (
              <Skeleton key={index} className="h-10 w-full" />
            ))}
          </div>
        ) : typesQuery.isError && typesQuery.data === undefined ? (
          <div className="p-4">
            <ErrorState
              compact
              title="Couldn't load event types"
              error={typesQuery.error}
              onRetry={() => { void typesQuery.refetch() }}
            />
          </div>
        ) : sorted.length === 0 ? (
          // The first thing a new project creates, so the empty state teaches
          // what a type is for; the header's "New type" button is the step.
          <div className="px-4 py-8">
            <EmptyState
              icon={Shapes}
              title="No event types yet"
              description="A type holds the fields its events share, e.g. Screen View carries screen_name. Create one to categorize your events."
            />
          </div>
        ) : (
          // The shared table. `scroll={false}`: the panel body is already the
          // sideways-scrolling region, and a second one inside it would be a
          // nested scroller. Required, Sensitive and Owner are the columns a
          // phone can do without; they come back from `md` up.
          <Table scroll={false} aria-label="Event types">
            <TableHeader>
              <TableRow className="bg-bg-sunken">
                <Th>Type</Th>
                <Th>Fields</Th>
                {showHealth && <Th>Health</Th>}
                <Th align="right" wideOnly>Required</Th>
                {showSensitive && <Th wideOnly>Sensitive</Th>}
                {showOwner && <Th wideOnly>Owner</Th>}
                {/* About who must approve a merge, not the type's state: the
                    column read "Status: gated". */}
                {showStatus && <Th>Merge approval</Th>}
                <Th className="w-10"><span className="sr-only">Details</span></Th>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sorted.map((et) => (
                <ListRow key={et.id}>
                  <Td>
                    <div className="flex items-center gap-2.5">
                      <span
                        className="size-[9px] shrink-0 rounded-sm"
                        style={{ background: et.color || DEFAULT_ENTITY_COLOR }}
                        aria-hidden="true"
                      />
                      <div className="min-w-0">
                        {/* A real link, not a `role="button"` row: the row keeps
                            its cell semantics, so a screen reader still reads the
                            column headers. */}
                        <Link
                          to={projectPath(currentOrgSlug(), slug, `/event-types/${et.id}`)}
                          className="text-body font-semibold hover:underline text-fg"
                        >
                          {et.display_name}
                        </Link>
                        {/* The type's own key, as the detail header shows it. A
                            naming rule appears only when a scan really names
                            this type's events: a made-up `name_*` glob read as
                            a convention no event follows. */}
                        <div className="mono text-caption text-fg-tertiary">
                          {et.name}
                          {et.event_name_format && (
                            <>
                              <span className="font-sans"> · named by </span>
                              <span title="The scan rule this type's events are named by">
                                {et.event_name_format}
                              </span>
                            </>
                          )}
                        </div>
                      </div>
                    </div>
                  </Td>
                  {/* Counts are figures: sans + tabular digits. */}
                  <Td>
                    <span className="tnum">{et.field_definitions.length}</span>
                  </Td>
                  {showHealth && (
                    <Td>
                      {(() => {
                        const health = healthByType?.get(et.id)
                        if (!health) {
                          return (
                            <span className="inline-flex items-center gap-1 text-fg-tertiary">
                              —
                              <InfoTip
                                help="No scored events on the main plan."
                                label={`About health for ${et.display_name}`}
                              />
                            </span>
                          )
                        }
                        return <AggregateHealthPopover health={health} name={et.display_name} />
                      })()}
                    </Td>
                  )}
                  <Td align="right" wideOnly>
                    <span className="tnum text-fg-secondary">
                      {requiredFieldCount(et)}
                    </span>
                  </Td>
                  {showSensitive && (
                    <Td wideOnly>
                      {sensitiveFieldCount(et) > 0 ? (
                        <Chip tone="warning" size="xs">
                          {sensitiveFieldCount(et)}
                        </Chip>
                      ) : (
                        <span className="text-fg-tertiary">—</span>
                      )}
                    </Td>
                  )}
                  {showOwner && (
                    <Td wideOnly>
                      {(() => {
                        const owners = ownersByType.get(et.id) ?? []
                        const [firstOwner] = owners
                        if (!firstOwner) {
                          return <span className="text-fg-tertiary">—</span>
                        }
                        return (
                          <span className="text-body-sm text-fg-tertiary">
                            {firstOwner.user_name || firstOwner.user_email}
                            {owners.length > 1 ? ` +${owners.length - 1}` : ''}
                          </span>
                        )
                      })()}
                    </Td>
                  )}
                  {showStatus && (
                    <Td>
                      {(() => {
                        const owners = ownersByType.get(et.id)
                        if (owners === undefined) {
                          return (
                            <span className="text-fg-tertiary" title="Owners not known yet">
                              —
                            </span>
                          )
                        }
                        return owners.length > 0 ? (
                          <Chip
                            tone="accent"
                            size="xs"
                            title="Has owners — a branch that edits this type needs an owner's approval to merge"
                          >
                            Owner approval
                          </Chip>
                        ) : (
                          <Chip
                            tone="neutral"
                            size="xs"
                            title="No owners — anyone can merge changes to this type"
                          >
                            {/* The detail header's words for the same state. */}
                            Open to merge
                          </Chip>
                        )
                      })()}
                    </Td>
                  )}
                  <Td>
                    <ChevronRight
                      className="size-3.5 text-fg-tertiary"
                      aria-hidden="true"
                    />
                  </Td>
                </ListRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Panel>
    </PageContainer>
  )
}
