import { orgRoot } from '@/lib/activeOrg'

/** Plan branches for one project — `GET /projects/{slug}/branches`. */
export const planBranchesKey = (slug: string | undefined) => [...orgRoot(), 'planBranches', slug] as const

/** The caller's cross-project branch review queue — `GET /me/branch-reviews`. */
export const myBranchReviewsKey = () => [...orgRoot(), 'myBranchReviews'] as const

/** The list WITH ahead/behind counts. A sibling of `planBranchesKey`, not an
 * extension: the counted list builds one plan snapshot per open branch plus
 * one for main, with no cap, and a status change (submit, approve, request
 * changes) moves no count. So it is refreshed only by what changes a plan —
 * see `invalidateBranchCounts` in pages/settings/branches/branchQueryKeys.ts —
 * not by every invalidation of the plain list. */
export const planBranchCountsKey = (slug: string) => [...orgRoot(), 'planBranchCounts', slug] as const

/** One branch's review screen: its diff against main, detail, conflicts,
 * comments and implementation tickets. Which of them each branch action
 * refreshes lives next to the Branches tab (branches/branchQueryKeys.ts). */
export const planBranchDiffKey = (slug: string, branchId: string | undefined) =>
  [...orgRoot(), 'planBranchDiff', slug, branchId] as const
export const planBranchDetailKey = (slug: string, branchId: string) =>
  [...orgRoot(), 'planBranchDetail', slug, branchId] as const
export const planBranchConflictsKey = (slug: string, branchId: string) =>
  [...orgRoot(), 'planBranchConflicts', slug, branchId] as const
/** "As merged": one event of a branch as main will hold it after the merge.
 * Under the branch's own prefix, so one invalidation refreshes every target. */
export const planBranchTransferPreviewKey = (
  slug: string,
  branchId: string,
  target: string,
  mode: string,
  entries: unknown,
) => [...orgRoot(), 'planBranchTransferPreview', slug, branchId, target, mode, entries] as const
export const planBranchMergePreviewRootKey = (slug: string, branchId: string) =>
  [...orgRoot(), 'planBranchMergePreview', slug, branchId] as const
export const planBranchMergePreviewKey = (
  slug: string,
  branchId: string,
  target: { eventId: string } | { eventType: string; eventName: string } | null,
) =>
  [
    ...planBranchMergePreviewRootKey(slug, branchId),
    target === null
      ? null
      : 'eventId' in target
        ? { eventId: target.eventId }
        : { eventType: target.eventType, eventName: target.eventName },
  ] as const
/** The "Update from main" dialog's preview. */
export const planBranchUpdatePreviewKey = (slug: string, branchId: string) =>
  [...orgRoot(), 'planBranchUpdatePreview', slug, branchId] as const
export const planBranchCommentsKey = (slug: string, branchId: string) =>
  [...orgRoot(), 'planBranchComments', slug, branchId] as const
export const planBranchTicketsKey = (slug: string, branchId: string) =>
  [...orgRoot(), 'planBranchImplementationTickets', slug, branchId] as const

/**
 * Project variables, ITEMS ONLY — `variablesApi.list`, an array.
 *
 * The fourth drift, and the first that crashed rather than went stale: four
 * queries shared the literal `['variables', slug, branchId]`, but VariablesTab
 * fetched `listPage`, whose value is the `{items, total}` envelope, while the
 * events table, the events page data hook and the event form fetched `list`,
 * whose value is the array. One cache, two shapes — so opening
 * Settings -> Variables and then switching to Events in the sidebar handed the
 * event rows an object, and `for (const variable of variables)` threw
 * "t is not iterable" on production.
 *
 * Same spelling, different value shape: the key-spelling check below would not
 * have caught it, which is exactly why the two shapes now have two keys.
 */
export const variablesKey = (slug: string | undefined, branchId?: string | null) =>
  [...projectVariablesKey(slug), branchId] as const

/**
 * EVERY variables cache for a project, across all branches.
 *
 * For a caller that changes variables without knowing which branch is on
 * screen — the owner-only retirement pass in the project danger zone resolves
 * the branch server-side, so that button holds a slug and nothing else. React
 * Query matches invalidations by prefix and this is a strict prefix of
 * {@link variablesKey}, so one call refreshes the settings table whichever
 * branch it is showing. Invalidating `variablesKey(slug)` instead would build
 * `['variables', slug, undefined]`, which matches no branch-scoped cache at all.
 */
export const projectVariablesKey = (slug: string | undefined) => [...orgRoot(), 'variables', slug] as const

/**
 * Project variables, PAGE ENVELOPE — `variablesApi.listPage`, `{items, total}`.
 *
 * Deliberately an extension of {@link variablesKey} rather than a sibling: React
 * Query matches invalidations by prefix, so every existing
 * `invalidateQueries({ queryKey: variablesKey(...) })` still refreshes both
 * caches after a variable is created, edited or deleted.
 */
export const variablesPageKey = (slug: string | undefined, branchId?: string | null) =>
  [...variablesKey(slug, branchId), 'page'] as const

/**
 * EVERY event-type cache for a project, across all branches.
 *
 * The fifth drift, and the same prefix trap as {@link projectVariablesKey}: two
 * readers hold a project but no branch — the Scans tab, which maps type ids to
 * names for its "Review events" deep links, and the alert-rule editor's filter
 * rows — so they fetched `['eventTypes', slug]`. Every mutation invalidated the
 * branch-scoped `['eventTypes', slug, branchId]`, and a three-element filter is
 * never a prefix of a two-element key, so renaming or deleting a type left both
 * of those surfaces pointing at a name that no longer existed.
 *
 * Invalidate THIS one after a write: it is a strict prefix of
 * {@link eventTypesKey}, so it refreshes the branch-scoped caches too.
 */
export const projectEventTypesKey = (slug: string | undefined) => [...orgRoot(), 'eventTypes', slug] as const

/** Event types for one project on one branch — `eventTypesApi.list(slug, branchId)`. */
export const eventTypesKey = (slug: string | undefined, branchId?: string | null) =>
  [...projectEventTypesKey(slug), branchId] as const

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------

/** Every events-list cache in every project. */
export const eventsRootKey = () => [...orgRoot(), 'events'] as const
export const projectEventsKey = (slug: string | undefined) => [...eventsRootKey(), slug] as const
export const branchEventsKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectEventsKey(slug), branchId] as const

/** The events table: one branch's list under the table's filters and sort. */
export const eventsListKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  filters: {
    filterEtId: string | undefined
    debouncedSearch: string
    queryStatuses: readonly string[] | undefined
    filterTag: string
    filterSilentDays: number | undefined
    filterReviewed: boolean | undefined
    filterOpenQuestions: boolean | undefined
    sort: string
    /** F23; last and only when set, so every other key keeps its shape. */
    filterProperty?: string
    /** `?owner=me`; after it and only when set, for the same reason. */
    filterOwnedByMe?: boolean
    /** `?ready=needs-owner`; same rule: only when set. */
    filterNeedsOwner?: boolean
    /** Per-column field filters (`name=value`), sorted; only when non-empty. */
    fieldFilter?: readonly string[]
    /** Per-column meta-field filters (`name=value`), sorted; only when non-empty. */
    metaFilter?: readonly string[]
  },
) =>
  [
    ...branchEventsKey(slug, branchId),
    filters.filterEtId,
    filters.debouncedSearch,
    filters.queryStatuses,
    filters.filterTag,
    filters.filterSilentDays,
    filters.filterReviewed,
    filters.filterOpenQuestions,
    filters.sort,
    ...(filters.filterProperty ? [filters.filterProperty] : []),
    ...(filters.filterOwnedByMe ? ['owner:me'] : []),
    ...(filters.filterNeedsOwner ? ['ready:needs-owner'] : []),
    ...(filters.fieldFilter?.length ? [{ field_filter: filters.fieldFilter }] : []),
    ...(filters.metaFilter?.length ? [{ meta_filter: filters.metaFilter }] : []),
  ] as const

/**
 * The sample of a type's events the single-event form reads the naming
 * convention off. Under the branch's events, so a create refreshes it.
 */
export const eventNameSampleKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventTypeId: string,
) => [...branchEventsKey(slug, branchId), 'nameSample', eventTypeId] as const

/**
 * One page of the event roster every search-as-you-type picker reads
 * (`eventRosterQuery`). The pickers share it: the same search asks for the same
 * page. The fixed `'picker'` segment keeps a typed search from landing on a
 * sibling key such as `inReviewCount`.
 */
export const eventsPickerKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  search: string,
) => [...branchEventsKey(slug, branchId), 'picker', search] as const

/** How many events on a branch wait for review. */
export const eventsInReviewCountKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...branchEventsKey(slug, branchId), 'inReviewCount'] as const

/** One event. */
export const projectEventKey = (slug: string | undefined) => [...orgRoot(), 'event', slug] as const
export const branchEventKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectEventKey(slug), branchId] as const
export const eventKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string | null | undefined,
) => [...branchEventKey(slug, branchId), eventId] as const

export const projectEventTagsKey = (slug: string | undefined) => [...orgRoot(), 'eventTags', slug] as const
export const eventTagsKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectEventTagsKey(slug), branchId] as const

export const projectEventHistoryKey = (slug: string | undefined) => [...orgRoot(), 'eventHistory', slug] as const
export const branchEventHistoryKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectEventHistoryKey(slug), branchId] as const
export const eventHistoryKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string,
) => [...branchEventHistoryKey(slug, branchId), eventId] as const

export const eventWarehouseSqlKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string,
) => [...orgRoot(), 'eventWarehouseSql', slug, branchId, eventId] as const

/** Every identity probe on one branch, whatever the type and name — what a
 *  create invalidates, since the name it just took is no longer free. */
export const branchEventIdentityProbesKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
) => [...orgRoot(), 'eventIdentityProbe', slug, branchId] as const

/** Which of a list of names already identify events of that type (one
 *  exact-name lookup); under the branch's probes, so a create invalidates it. */
export const eventIdentityLookupKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventTypeId: string,
  names: readonly string[],
) => [...branchEventIdentityProbesKey(slug, branchId), eventTypeId, 'names', names] as const

/** Whether a typed name already identifies an event of that type. */
export const eventIdentityProbeKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventTypeId: string,
  name: string | null,
) => [...orgRoot(), 'eventIdentityProbe', slug, branchId, eventTypeId, name] as const

export const eventImplementationTicketsKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string,
) => [...orgRoot(), 'eventImplementationTickets', slug, branchId, eventId] as const

/** A deprecated event's traffic next to its successor's (#258). */
export const eventMigrationKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string,
) => [...orgRoot(), 'eventMigration', slug, branchId, eventId] as const

export const eventCommentsKey = (slug: string, eventId: string) =>
  [...orgRoot(), 'eventComments', slug, eventId] as const
export const eventPhotosKey = (slug: string, eventId: string) =>
  [...orgRoot(), 'eventPhotos', slug, eventId] as const
export const eventPhotoCommentsKey = (slug: string, eventId: string, photoId: string) =>
  [...orgRoot(), 'eventPhotoComments', slug, eventId, photoId] as const
/** The instance-wide photo upload limit; the same for every project and event. */
export const photoLimitsKey = () => [...orgRoot(), 'photoLimits'] as const

/** Window metrics of the visible event rows, one cache per row bucket. */
export const projectEventWindowMetricsKey = (slug: string | undefined) =>
  [...orgRoot(), 'eventWindowMetrics', slug] as const
export const eventWindowMetricsKey = (slug: string | undefined, bucketIds: readonly string[]) =>
  [...projectEventWindowMetricsKey(slug), bucketIds.join(',')] as const

export const eventTypeDriftsRootKey = () => [...orgRoot(), 'eventTypeDrifts'] as const
export const eventTypeDriftsKey = (slug: string | undefined, eventTypeId: string) =>
  [...eventTypeDriftsRootKey(), slug, eventTypeId] as const

/** Every event-type cache in every project. */
export const eventTypesRootKey = () => [...orgRoot(), 'eventTypes'] as const

export const projectEventTypeOwnersKey = (slug: string | undefined) =>
  [...orgRoot(), 'eventTypeOwners', slug] as const
export const eventTypeOwnersKey = (slug: string | undefined, eventTypeId: string) =>
  [...projectEventTypeOwnersKey(slug), eventTypeId] as const

export const eventTypeDeletionImpactKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventTypeId: string,
) => [...orgRoot(), 'eventTypeDeletionImpact', slug, branchId, eventTypeId] as const

export const projectMetaFieldsKey = (slug: string | undefined) => [...orgRoot(), 'metaFields', slug] as const
export const metaFieldsKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectMetaFieldsKey(slug), branchId] as const

export const projectRelationsKey = (slug: string | undefined) => [...orgRoot(), 'relations', slug] as const
export const relationsKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectRelationsKey(slug), branchId] as const

export const projectPlanRevisionsKey = (slug: string | undefined) =>
  [...orgRoot(), 'planRevisions', slug] as const
export const planRevisionsKey = (slug: string | undefined, offset: number) =>
  [...projectPlanRevisionsKey(slug), offset] as const
export const planRevisionDiffKey = (
  slug: string | undefined,
  revisionId: string | null | undefined,
  compareTo: string | null | undefined,
) => [...orgRoot(), 'planRevisionDiff', slug, revisionId, compareTo] as const

/** Variables settings table, filtered by usage. */
export const variablesUsagePageKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  usageFilter: string,
) => [...variablesPageKey(slug, branchId), usageFilter] as const

export const branchVariableDriftsKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...orgRoot(), 'variable-drifts', slug, branchId] as const
export const variableDriftsKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  variableId: string,
) => [...branchVariableDriftsKey(slug, branchId), variableId] as const
/** The drifts one event's values show. */
export const eventVariableDriftsKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string,
) => [...branchVariableDriftsKey(slug, branchId), 'event', eventId] as const

/**
 * Property drift (F23, #306) — `propertyDriftsApi.list`. Main-only on the
 * server (drift is detected against main), so no branch segment. Every list
 * extends the project prefix, so one invalidation after a triage refreshes
 * the event page's list and the Properties page's roster together.
 */
export const projectPropertyDriftsKey = (slug: string | undefined) =>
  [...orgRoot(), 'property-drifts', slug] as const
/** The active drifts of one event. */
export const eventPropertyDriftsKey = (slug: string | undefined, eventId: string) =>
  [...projectPropertyDriftsKey(slug), 'event', eventId] as const
/** The active type changes of the project (per property, no event). */
export const typeChangePropertyDriftsKey = (slug: string | undefined) =>
  [...projectPropertyDriftsKey(slug), 'type_change'] as const
/** Every active drift of the project. */
export const activePropertyDriftsKey = (slug: string | undefined) =>
  [...projectPropertyDriftsKey(slug), 'active'] as const

export const variableOverridesKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  variableId: string,
) => [...orgRoot(), 'variable-overrides', slug, branchId, variableId] as const

/** Every property-list read on a branch, from either side (F23): one prefix to
 *  invalidate after any entry write. The per-property overrides list reads the
 *  same rows and sits under `variableOverridesKey`. */
export const branchPropertyEntriesKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...orgRoot(), 'property-entries', slug, branchId] as const
/** An event's property list. */
export const eventPropertiesKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  eventId: string,
) => [...branchPropertyEntriesKey(slug, branchId), 'event', eventId] as const
/** The events one property is on. */
export const propertyEventsKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  variableId: string,
) => [...branchPropertyEntriesKey(slug, branchId), 'property', variableId] as const
/** Prefix of every `variableOverridesKey` on a branch. */
export const branchVariableOverridesKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...orgRoot(), 'variable-overrides', slug, branchId] as const

export const branchVariableValuesKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...orgRoot(), 'variable-values', slug, branchId] as const
export const variableValuesKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  variableId: string,
) => [...branchVariableValuesKey(slug, branchId), variableId] as const

/**
 * Duplicate detection (F12, #265). Under the branch's events prefix, so any
 * event write — a create, a deprecate, a successor — refreshes what the form
 * and the Duplicates page say about the catalog.
 */
export const branchDuplicatesKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...branchEventsKey(slug, branchId), 'duplicates'] as const
/** One duplicate-check request; `payload` is the candidates, serialized. */
export const duplicateCheckKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  payload: string,
) => [...branchDuplicatesKey(slug, branchId), 'check', payload] as const
/** The Duplicates page's cluster pages. */
export const duplicateClustersKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...branchDuplicatesKey(slug, branchId), 'clusters'] as const

/**
 * Plan health score (F15, #268). Health is about the MAIN plan only, so the
 * family sits beside the branch caches under the project's events prefix
 * (`['events', slug, 'health', …]`), not under one of them: an invalidation of
 * `projectEventsKey(slug)` refreshes it, while the optimistic patches that walk
 * `branchEventsKey(slug, branchId)` expecting list pages never reach it.
 */
export const projectHealthRootKey = (slug: string | undefined) =>
  [...projectEventsKey(slug), 'health'] as const
/** The catalog's batch read for one chunk of loaded ids. */
export const eventsHealthKey = (slug: string | undefined, ids: readonly string[]) =>
  [...projectHealthRootKey(slug), 'events', ids.join(',')] as const
/** One event's breakdown — `GET /projects/{slug}/events/{id}/health`. */
export const eventHealthKey = (slug: string | undefined, eventId: string | undefined) =>
  [...projectHealthRootKey(slug), 'event', eventId] as const
/** `GET /projects/{slug}/health/event-types`. */
export const eventTypesHealthKey = (slug: string | undefined) =>
  [...projectHealthRootKey(slug), 'eventTypes'] as const
/** `GET /projects/{slug}/health?trend_days=N`. */
export const projectHealthKey = (slug: string | undefined, trendDays: number) =>
  [...projectHealthRootKey(slug), 'project', trendDays] as const
