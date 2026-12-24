import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { DuplicateMatch, EventType, FieldDefinition, ImpactChange } from '@/types'
import { eventsApi } from '@/api/events'
import { scansApi } from '@/api/scans'
import { visibleDuplicates } from '@/components/duplicates/duplicateHints'
import { useDuplicateCheck } from '@/components/duplicates/useDuplicateCheck'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { eventNameSampleKey, scansKey } from '@/lib/queryKeys'
import type { DuplicateSource } from '../duplicateEvent'
import {
  breaksNameConvention,
  inferNameConvention,
  NAME_SAMPLE_SIZE,
} from '../eventNameConvention'
import { useEventIdentityProbe, type CreatedIdentity } from '../useEventIdentityProbe'
import { applyEventNameFormat, nameFormatBaseColumns } from '../utils'
import {
  computeBreakdownOptions,
  computeDuplicateCandidates,
  computeInvalidJsonFieldLabels,
  computeInvalidNumberFieldLabels,
  computeMissingFieldLabels,
  nameFormatOf,
  type StoredFieldValue,
} from './eventFormValidation'

export type EventReplacement = Pick<DuplicateMatch, 'event_id' | 'name'> & { eventTypeId: string }

export function useEventFormChecks({
  slug,
  branchId,
  isNew,
  editable,
  eventTypes,
  selectedEt,
  sortedFields,
  fieldValues,
  storedFieldValues,
  metricBreakdownColumns,
  name,
  description,
  duplicateOf,
  createdHere,
}: {
  slug: string
  branchId: string | null
  isNew: boolean
  editable: boolean
  eventTypes: readonly EventType[]
  selectedEt: EventType | undefined
  sortedFields: readonly FieldDefinition[]
  fieldValues: Record<string, string>
  storedFieldValues: ReadonlyMap<string, StoredFieldValue>
  metricBreakdownColumns: readonly string[]
  name: string
  description: string
  duplicateOf: DuplicateSource | undefined
  createdHere: readonly CreatedIdentity[]
}) {
  const etId = selectedEt?.id ?? ''

  // The breakdown picker below asks the project's scan configs which warehouse
  // columns it can actually collect. Nothing else reads them here any more:
  // the naming rule used to be picked out of this list by event_type_id, which
  // on a plan branch never matched — a branch copy of the type has a new id no
  // config names — so the form offered free text where a scan rule governed.
  // The server now resolves the rule onto the type itself.
  const { data: scanConfigs } = useQuery({
    queryKey: scansKey(slug),
    queryFn: () => scansApi.list(slug),
  })
  // Scan naming rule: when a scan generates names for this event type, manual
  // creation must use the SAME template or the event never merges with its
  // scan-generated counterpart (identity keys on the formatted name). Read off
  // the type, which the form loads in branch context, so a branch copy carries
  // its main counterpart's rule.
  const nameFormat = isNew && selectedEt ? selectedEt.event_name_format ?? null : null
  const generatedName = useMemo(() => {
    if (!nameFormat) return null
    const valuesByField: Record<string, string> = {}
    for (const field of sortedFields) {
      const value = fieldValues[field.id]
      if (value) valuesByField[field.name] = value
    }
    return applyEventNameFormat(nameFormat, valuesByField)
  }, [nameFormat, sortedFields, fieldValues])
  // The rows that decide the name, so the card below can say so. Without this
  // the reader had to map "Fill field values for: category, action, label" —
  // raw warehouse columns — onto rows labelled "Category", "Action", "Label",
  // and a dotted key named no row at all.
  const namingColumns = useMemo(() => nameFormatBaseColumns(nameFormat), [nameFormat])
  const namingFields = useMemo(
    () => sortedFields.filter(field => namingColumns.has(field.name)),
    [sortedFields, namingColumns],
  )
  const namingFieldIds = useMemo(() => namingFields.map(field => field.id), [namingFields])

  // The identity the probe already knows is taken: what this form created,
  // plus — on a duplicate — the source, which the copied values recompose
  // under a scan rule. The source is NOT in `createdHere`: this form did not
  // create it, and the "has just created" block must not claim it did.
  const knownIdentities = useMemo(
    () =>
      duplicateOf
        ? [
            ...createdHere,
            {
              id: duplicateOf.id,
              name: nameFormatOf(eventTypes, duplicateOf.eventTypeId) ? duplicateOf.identity : duplicateOf.name,
              eventTypeId: duplicateOf.eventTypeId,
            },
          ]
        : createdHere,
    [createdHere, duplicateOf, eventTypes],
  )

  const breakdownOptions = useMemo(
    () => computeBreakdownOptions(sortedFields, scanConfigs, metricBreakdownColumns),
    [sortedFields, scanConfigs, metricBreakdownColumns],
  )
  const missingFieldLabels = useMemo(
    () => computeMissingFieldLabels(generatedName, sortedFields),
    [generatedName, sortedFields],
  )
  const invalidJsonFieldLabels = useMemo(
    () => computeInvalidJsonFieldLabels(sortedFields, fieldValues, storedFieldValues),
    [sortedFields, fieldValues, storedFieldValues],
  )
  const invalidNumberFieldLabels = useMemo(
    () => computeInvalidNumberFieldLabels(sortedFields, fieldValues, storedFieldValues),
    [sortedFields, fieldValues, storedFieldValues],
  )

  const completedName =
    generatedName && generatedName.missing.length === 0 ? generatedName.name : null
  // A typed name is probed too: the check used to run only for a name a
  // scan rule composes, so on any other type "Save and add another" followed
  // by an unchanged Create made a byte-identical second event.
  const typedName = !generatedName && isNew ? name.trim() : ''
  const identityTaken = useEventIdentityProbe({
    slug,
    branchId,
    eventTypeId: etId,
    completedName: generatedName ? completedName : typedName || null,
    enabled: isNew,
    createdHere: knownIdentities,
  })
  // Under a scan rule the composed name IS the scan identity, and the server
  // refuses a second holder (409): a hard block, as before. Without one the
  // backend allows namesakes on purpose (models/event.py), so an existing
  // namesake is a warning — but repeating a name this form has just created is
  // a second press, never a plan, and blocks until the name changes.
  const identityBlocks = !!generatedName && identityTaken !== null
  const repeatsCreated =
    typedName !== ''
    && createdHere.some(item => item.name === typedName && item.eventTypeId === etId)
  // A duplicate prefills the source's name on a type without a rule. Saving it
  // unchanged makes a byte-identical second event, so it blocks the same way.
  const repeatsSource =
    !!duplicateOf
    && !repeatsCreated
    && typedName !== ''
    && typedName === duplicateOf.name
    && etId === duplicateOf.eventTypeId
  const namesake = !generatedName && !repeatsCreated && !repeatsSource ? identityTaken : null
  // Under a rule, the copied values compose the source's own identity until a
  // naming field changes; the block below says so instead of "open it instead".
  const identityIsSource = !!duplicateOf && identityTaken?.id === duplicateOf.id

  // The convention this type's own events follow, read off a few of them:
  // the placeholder shows one, and a name in another style is pointed
  // out without blocking. Only for a free name — a rule writes the name itself.
  const nameSampleQuery = useQuery({
    queryKey: eventNameSampleKey(slug, branchId, etId),
    queryFn: ({ signal }) =>
      eventsApi.list(slug, { event_type_id: etId, limit: NAME_SAMPLE_SIZE }, branchId, signal),
    enabled: isNew && !!etId && !nameFormat,
    staleTime: 60_000,
    // Advisory: without a sample the placeholder stays generic.
    meta: SILENT_ERROR_META,
  })
  const nameConvention = useMemo(
    () => inferNameConvention((nameSampleQuery.data?.items ?? []).map(item => item.name)),
    [nameSampleQuery.data],
  )

  // Near-duplicates and the project's naming convention, asked of the server
  // while the name and the values are typed (F12, #265). Advisory: nothing
  // here blocks Save. Only for a new event — an existing one already is the
  // catalog entry the check would compare against.
  const duplicateCandidates = useMemo(
    () =>
      computeDuplicateCandidates({
        isNew,
        etId,
        generatedName,
        completedName,
        name,
        description,
        fieldValues,
      }),
    [isNew, etId, generatedName, completedName, name, description, fieldValues],
  )
  const duplicateCheck = useDuplicateCheck({
    slug,
    branchId,
    candidates: duplicateCandidates,
    enabled: isNew && editable,
  })
  const duplicateResult = duplicateCheck.results?.[0]
  // The exact namesake has its own line above, and an event this form has just
  // created is not a duplicate the author needs pointing at.
  const duplicateExclude = useMemo(() => {
    const ids = new Set(createdHere.map(item => item.id))
    if (identityTaken) ids.add(identityTaken.id)
    // The event being duplicated is named by the notice already.
    if (duplicateOf) ids.add(duplicateOf.id)
    return ids
  }, [createdHere, identityTaken, duplicateOf])
  // "Mark as replacement": `EventCreate` takes no successor (a new event has
  // no predecessor to name), so the marked event is retired AFTER the create —
  // deprecated, with the new event as its successor, through the ordinary
  // update. The same two fields the Duplicates page's merge sets.
  // Remembers the type it was marked under: a match belongs to one answer
  // about one would-be event, and the form describing another type is not it.
  const [replaces, setReplaces] = useState<EventReplacement | null>(null)
  // Adjust-during-render with an equality guard (the idiom used for
  // `justCreated` below): the mark is dropped the moment the event type
  // changes, or once the latest answer — not one still in flight, which is
  // `undefined` — no longer lists the marked event. Otherwise a save would
  // deprecate an event nothing on screen still points at.
  if (
    replaces !== null
    && (replaces.eventTypeId !== etId
      || (duplicateResult !== undefined
        && !duplicateResult.duplicates.some(match => match.event_id === replaces.event_id)))
  ) {
    setReplaces(null)
  }
  const replacesImpact = useMemo(
    (): ImpactChange[] => (replaces ? [{ kind: 'event', id: replaces.event_id, change: 'deprecate' }] : []),
    [replaces],
  )
  // How many matches the hints list, for the form's one live region.
  const duplicateMatchCount = visibleDuplicates(duplicateResult, duplicateExclude).length
  // The server's lint supersedes the sample-based pointer below once it has
  // something to say, so the same advice is not given twice.
  const serverLintShown = (duplicateResult?.lint.length ?? 0) > 0 || !!duplicateResult?.suggestion
  const offConvention =
    !generatedName && isNew && !namesake && !serverLintShown && breaksNameConvention(name, nameConvention)
  const composedName = generatedName ? generatedName.name : name

  return {
    nameFormat,
    generatedName,
    namingColumns,
    namingFields,
    namingFieldIds,
    breakdownOptions,
    missingFieldLabels,
    invalidJsonFieldLabels,
    invalidNumberFieldLabels,
    typedName,
    identityTaken,
    identityBlocks,
    repeatsCreated,
    repeatsSource,
    namesake,
    identityIsSource,
    nameConvention,
    duplicateResult,
    duplicateExclude,
    replaces,
    setReplaces,
    replacesImpact,
    duplicateMatchCount,
    offConvention,
    composedName,
  }
}
