import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type {
  Event as TEvent,
  EventMutationResponse,
  EventType,
  MetaFieldDefinition,
  Variable,
} from '@/types'
import { ImpactNotice } from '@/components/dependencies/ImpactNotice'
import { ErrorState } from '@/components/error-state'
import { PageContainer } from '@/components/primitives/page-container'
import { PageHeader } from '@/components/primitives/page-header'
import { ReadOnlyNotice } from '@/components/states'
import { useDemoScenario, useDemoScenarioActions } from '@/demo/demoScenarioContext'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { useActiveBranchId } from '@/hooks/useBranch'
import { useConfirm } from '@/hooks/useConfirm'
import { useOwnerCandidates } from '@/hooks/useOwnerCandidates'
import { useServerDraft } from '@/hooks/useServerDraft'
import { useUnsavedChangesGuard } from '@/hooks/useUnsavedChangesGuard'
import { useCanWriteProject } from '@/lib/permissions'
import { pluralize } from '@/lib/plural'
import type { EventDuplicate } from './duplicateEvent'
import { EventCodeUsage } from './EventCodeUsage'
import { EvFormDisabledContext } from './evFieldContext'
import { FieldValuesCard, MetaFieldsCard, TagsBreakdownsCard } from './EventFormCards'
import {
  eventDraftRebase,
  eventToDraft,
  eventUpdatePatch,
  newEventDraft,
  type EventDraft,
  type EventLifecycle,
} from './eventFormDraft'
import { EventsBackButton } from './eventFormLayout'
import {
  carryFieldValues,
  normalizeMetricBreakdownColumns,
  normalizeTag,
  withPendingChip,
} from './eventFormValues'
import { ownerFieldHint } from './eventOwner'
import { EventFormDetailsCard } from './form-parts/EventFormDetailsCard'
import { EventFormSaveBar } from './form-parts/EventFormSaveBar'
import {
  computeDraftSnapshot,
  computeImpactChanges,
  NO_CREATED,
} from './form-parts/eventFormValidation'
import { useBranchTicketPrefill } from './form-parts/useBranchTicketPrefill'
import { useEventFormChecks } from './form-parts/useEventFormChecks'
import { useEventFormSave } from './form-parts/useEventFormSave'
import type { CreatedIdentity } from './useEventIdentityProbe'
import { useEventTypeOwners } from './useEventTypeOwners'

export function EventForm({
  slug,
  eventTypes,
  metaFields,
  projectVariables,
  event,
  defaultEventTypeId,
  onClose,
  onCreated,
  hasOtherUnsavedInput = false,
  beforeActions,
  banner,
  lockedReason,
  lockedAction,
  duplicate,
  onDuplicate,
}: {
  slug: string
  eventTypes: EventType[]
  metaFields: MetaFieldDefinition[]
  projectVariables: Variable[]
  event: TEvent | null
  defaultEventTypeId?: string
  onClose: () => void
  /** Runs after a CREATE succeeds, with the event that was created, before the
   *  form closes. Return `false` to keep it from closing — the caller has taken
   *  over the navigation. Never called on an update: the event already existed,
   *  so there is nothing here that a save makes possible. `isOpen` says
   *  whether the author is still on this form: leaving while the create was in
   *  flight does not stop it, and must not be undone by a navigation. */
  onCreated?: (created: EventMutationResponse, isOpen: () => boolean) => Promise<boolean | void> | boolean | void
  /** Input the page holds outside the form (the draft discussion note) that
   *  leaving would also lose. */
  hasOtherUnsavedInput?: boolean
  /** Rendered above the action row. The create page's draft discussion note
   *  sat below "Create event", so an author working top to bottom pressed
   *  Create — and left the page — before reaching it. Outside the
   *  fieldset and not part of the payload. */
  beforeActions?: ReactNode
  /** Rendered under the page title, as part of the page: the branch banner. */
  banner?: ReactNode
  /**
   * Why this event cannot be saved from here even by an editor — a main event
   * opened while a branch is active. The form turns read-only,
   * the reason takes Save's place on the action bar, and `lockedAction` (the
   * banner's "Switch to main") takes the button's. It used to render a form
   * with no type and no field values whose Save answered "Event not found".
   */
  lockedReason?: ReactNode
  lockedAction?: ReactNode
  /**
   * A new event started from an existing one (Duplicate): the form opens
   * filled in from `seed`, still a CREATE form — `event` stays null, so every
   * "editing a saved row" branch below keeps its meaning. Read once, by the
   * state initializers: the page keys the form on the route so a new source
   * remounts it.
   */
  duplicate?: EventDuplicate
  /** The edit form's Duplicate action. A plain navigation: the router blocker
   *  asks once about unsaved edits, the way Cancel does. */
  onDuplicate?: () => void
}) {
  const branchId = useActiveBranchId()
  // A viewer reaching this page (a shared link, Back) gets the event read-only:
  // every control disabled and no Save, instead of a form whose Save is a 403.
  const canWrite = useCanWriteProject()
  // What the controls, the leave guard and the action row follow: a viewer
  // and a locked event are read the same way.
  const editable = canWrite && !lockedReason
  const { step: scenarioStep } = useDemoScenario()
  const { notifyStepCompleted } = useDemoScenarioActions()
  const { confirm, dialog: confirmDialog } = useConfirm()
  const formRef = useRef<HTMLFormElement>(null)
  // Brings a control of this form into view and puts the cursor in it.
  const focusFormField = (id: string) => {
    const target = formRef.current?.querySelector<HTMLElement>(`#${CSS.escape(id)}`)
    target?.scrollIntoView?.({ block: 'center' })
    target?.focus()
  }
  const isNew = !event
  // Never set together with `event`: a duplicate is a new event. Held as the
  // form opened, like every value seeded from it: the page rebuilds the object
  // on each render, and a new one must not re-run what depends on it.
  const [seed] = useState(() => (event ? undefined : duplicate?.seed))
  const [duplicateOf] = useState(() => (event ? undefined : duplicate?.source))
  // Follows the event: a refetch (a colleague's edit, a bulk change made from
  // the list) reaches every field the reader has not touched, and Save sends
  // only what they changed.
  const rebaseOptions = useMemo(() => eventDraftRebase(metaFields), [metaFields])
  const { draft, base, setDraft, patch, settle } = useServerDraft(
    event,
    source =>
      source
        ? eventToDraft(source)
        : newEventDraft(
            seed,
            // Preselect the only event type so a fresh form shows its fields at once.
            defaultEventTypeId ?? (eventTypes.length === 1 ? (eventTypes[0]?.id ?? '') : ''),
          ),
    rebaseOptions,
  )
  const {
    etId, name, title, description, ownerId,
    metricBreakdownColumns, tags, fieldValues, metaValues,
    lifecycle: { status, sunsetAt, supersededBy },
  } = draft
  const patchLifecycle = (next: Partial<EventLifecycle>) =>
    setDraft(current => ({ ...current, lifecycle: { ...current.lifecycle, ...next } }))
  const setName = (next: string) => patch({ name: next })
  const [tagInput, setTagInput] = useState('')
  const [breakdownInput, setBreakdownInput] = useState('')
  // Columns the event was ALREADY splitting by when the form opened. A column
  // added in this session has no collected rows behind it yet, so linking
  // straight to the Breakdowns tab would open an empty chart.
  const collectedBreakdownColumns = useMemo(
    () => new Set(event?.metric_breakdown_columns ?? []),
    [event],
  )
  // What the form must say about a field depends on the SAVED row, not only on
  // what is typed: `_authored_after_edit` freezes a value the moment its text
  // changes, and the box alone cannot tell a frozen value from a live one.
  const storedFieldValues = useMemo(
    () =>
      new Map(
        (event?.field_values ?? []).map(fv => [
          fv.field_definition_id,
          { value: fv.value, isAuthored: fv.is_authored ?? false },
        ]),
      ),
    [event],
  )

  // The owner used to be settable only from the list's bulk bar, after the
  // event existed; the form is where the analyst is when they know who it is
  // for. Only project members can be picked; both lists are open to viewers.
  const owners = useOwnerCandidates(slug)
  // With no owner picked, the type's owners answer for the event and the
  // health score counts them, so the hint names them. Only main's types have
  // owners.
  const { owners: typeOwners } = useEventTypeOwners(slug, etId, { enabled: branchId === null && !ownerId })
  const ownerHint = ownerFieldHint(ownerId, eventTypes.find(et => et.id === etId)?.display_name, typeOwners)

  const { activeBranchName, prefilledTicket } = useBranchTicketPrefill({
    slug,
    branchId,
    isNew,
    metaFields,
    seed,
    setDraft,
  })

  const selectedEt = eventTypes.find(e => e.id === etId)
  const sortedFields = useMemo(
    () => selectedEt ? [...selectedEt.field_definitions].sort((a, b) => a.order - b.order) : [],
    [selectedEt],
  )
  const numberFieldIds = new Set(
    sortedFields.filter(field => field.field_type === 'number').map(field => field.id),
  )
  const editedField = sortedFields.find(field => field.name === SCENARIO_SEEDED.editedFieldName)
  const editedFieldValue = editedField ? (fieldValues[editedField.id] ?? '') : ''
  const editFieldCoachStep = scenarioStep.id === 'edit-event/set-token'
    ? 'edit-event/set-token'
    : 'edit-event/set-value'
  const editFieldCoachActive =
    scenarioStep.id === 'edit-event/set-value' || scenarioStep.id === 'edit-event/set-token'

  // Reconcile the coach with the controlled value. A restored form, browser
  // autofill, or a missed input callback must not leave a satisfied step stuck.
  useEffect(() => {
    const value = editedFieldValue.trim()
    if (
      scenarioStep.id === 'edit-event/set-value' &&
      value === SCENARIO_SEEDED.editedFieldValue
    ) {
      notifyStepCompleted('edit-event/set-value')
    } else if (
      scenarioStep.id === 'edit-event/set-token' &&
      value === SCENARIO_SEEDED.editedFieldToken
    ) {
      notifyStepCompleted('edit-event/set-token')
    }
  }, [editedFieldValue, notifyStepCompleted, scenarioStep.id])

  // What the last "Save and add another" wrote. Cleared as soon as the form
  // describes a different event, so it can never label the one on screen now.
  const [justCreated, setJustCreated] = useState<string | null>(null)
  // Every event this form has created, for the identity check below.
  const [createdHere, setCreatedHere] = useState<CreatedIdentity[]>(NO_CREATED)

  const checks = useEventFormChecks({
    slug,
    branchId,
    isNew,
    editable,
    etId,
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
  })

  // A duplicate under a scan rule opens on the first field the name is built
  // from: changing the name is why one duplicates, and the Name box itself is
  // the rule's. Once, on mount, like the seed.
  const focusesNamingField = useRef(!!duplicateOf && checks.namingFieldIds.length > 0)
  useEffect(() => {
    if (!focusesNamingField.current) return
    focusesNamingField.current = false
    focusFormField(`field-${checks.namingFieldIds[0]}`)
  })

  // Adjust-during-render with an equality guard — this repo's idiom for state
  // that has to follow a computed value (see the comments in
  // ProjectAlertingTab.tsx). The moment the form composes a different name it is
  // describing a different event, so the "created" line must stop claiming it.
  if (justCreated !== null && checks.composedName !== justCreated) setJustCreated(null)

  // Text still sitting in the Tags and column inputs is part of the draft: it
  // is added on save, so it counts as a change and is what is sent.
  const effectiveTags = withPendingChip(tags, tagInput, normalizeTag)
  const effectiveBreakdownColumns = normalizeMetricBreakdownColumns(
    withPendingChip(metricBreakdownColumns, breakdownInput),
  )

  const savedName = event?.name
  const savedStatus = event?.status
  const impactChanges = useMemo(
    () => computeImpactChanges(event, checks.composedName, savedName, savedStatus, status),
    [event, checks.composedName, savedName, savedStatus, status],
  )

  // What an update sends: the fields that differ from the event as last read.
  // Text left in the chip inputs is part of the draft, as above.
  const draftToSend: EventDraft = {
    ...draft,
    name: checks.composedName,
    tags: effectiveTags,
    metricBreakdownColumns: effectiveBreakdownColumns,
  }
  const payloadOptions = { metaFields, numberFieldIds }
  const updatePatch = event ? eventUpdatePatch(draftToSend, base, payloadOptions) : null

  const draftSnapshot = computeDraftSnapshot({
    etId,
    name,
    title,
    description,
    status,
    ownerId,
    sunsetAt,
    supersededBy,
    effectiveBreakdownColumns,
    effectiveTags,
    fieldValues,
    metaValues,
    prefilledTicket,
  })
  // The draft as it was when the form opened, or as the last "Save and add
  // another" wrote it.
  const [savedSnapshot, setSavedSnapshot] = useState(draftSnapshot)
  // A viewer's form is disabled and so never dirty.
  const unsaved = useUnsavedChangesGuard(
    editable
    && ((updatePatch ? Object.keys(updatePatch).length > 0 : draftSnapshot !== savedSnapshot)
      || hasOtherUnsavedInput),
  )

  const toggleBreakdown = (column: string) =>
    setDraft(current => ({
      ...current,
      metricBreakdownColumns: current.metricBreakdownColumns.includes(column)
        ? current.metricBreakdownColumns.filter(item => item !== column)
        : normalizeMetricBreakdownColumns([...current.metricBreakdownColumns, column]),
    }))
  const commitTag = () => {
    setDraft(current => ({ ...current, tags: withPendingChip(current.tags, tagInput, normalizeTag) }))
    setTagInput('')
  }
  const commitBreakdown = () => {
    setDraft(current => ({
      ...current,
      metricBreakdownColumns: normalizeMetricBreakdownColumns(
        withPendingChip(current.metricBreakdownColumns, breakdownInput),
      ),
    }))
    setBreakdownInput('')
  }
  const setFieldValue = (fieldId: string, value: string) =>
    setDraft(current => ({ ...current, fieldValues: { ...current.fieldValues, [fieldId]: value } }))

  // Changing the type used to wipe every field value without a word.
  // Values move to the new type's field of the same name; only when some cannot
  // follow does the form ask before dropping them.
  const changeEventType = async (nextId: string) => {
    const nextType = eventTypes.find(et => et.id === nextId)
    const carried = carryFieldValues(sortedFields, nextType?.field_definitions ?? [], fieldValues)
    if (carried.dropped.length > 0) {
      const ok = await confirm({
        title: 'Change the event type?',
        message: `${nextType ? nextType.display_name : 'No type'} has no field for ${carried.dropped.join(', ')}, so ${
          pluralize(carried.dropped.length, 'that value is', 'those values are')
        } cleared. Values of fields with the same name are kept.`,
        confirmLabel: 'Change type',
        variant: 'primary',
      })
      if (!ok) return
    }
    patch({ etId: nextId, fieldValues: carried.values })
  }

  const { saveMut, cannotSave, submitted, shownErrors, missingLabels, attemptSave } = useEventFormSave({
    slug,
    branchId,
    event,
    seed,
    etId,
    eventTypesCount: eventTypes.length,
    name,
    sortedFields,
    fieldValues,
    generatedName: checks.generatedName,
    namingColumns: checks.namingColumns,
    namingFieldIds: checks.namingFieldIds,
    identityBlocks: checks.identityBlocks,
    repeatsCreated: checks.repeatsCreated,
    repeatsSource: checks.repeatsSource,
    invalidJsonFieldLabels: checks.invalidJsonFieldLabels,
    invalidNumberFieldLabels: checks.invalidNumberFieldLabels,
    replaces: checks.replaces,
    setReplaces: checks.setReplaces,
    draftToSend,
    draftSnapshot,
    base,
    updatePatch,
    payloadOptions,
    rebaseOptions,
    effectiveTags,
    effectiveBreakdownColumns,
    patch,
    setTagInput,
    setBreakdownInput,
    setSavedSnapshot,
    setCreatedHere,
    setJustCreated,
    settle,
    releaseUnsaved: unsaved.release,
    editedFieldValue,
    notifyStepCompleted,
    onCreated,
    onClose,
    focusFormField,
    formRef,
  })

  const typeLabel = selectedEt?.display_name ?? etId

  return (
    // The narrow page container: the shell already pads the page, so
    // the form starts at the same left edge as the list it came from instead
    // of its own centred, re-padded 880px column.
    <PageContainer width="narrow" className="space-y-0 pb-0">
      {unsaved.dialog}
      {confirmDialog}
      <form
        ref={formRef}
        noValidate
        onSubmit={e => { e.preventDefault(); attemptSave(true) }}
      >
        <PageHeader
          className="mb-[18px]"
          eyebrow="Events · Event"
          // The edited event is named, as the metric editor names its metric:
          // a generic "Edit event" left the page without the event's name.
          title={isNew ? 'New event' : `${canWrite ? 'Edit' : 'Event'} · ${event!.name}`}
          back={<EventsBackButton onClick={onClose} />}
        />
        {banner}
        {!canWrite && <ReadOnlyNotice className="mb-[18px]" />}

        {/* `disabled` on a fieldset reaches every native control inside it, so
            the read-only view needs no per-field flag. `contents` keeps it out
            of the layout. */}
        <fieldset disabled={!editable} className="contents">
        <EvFormDisabledContext.Provider value={!editable}>
          <EventFormDetailsCard
            slug={slug}
            branchId={branchId}
            event={event}
            isNew={isNew}
            editable={editable}
            isSaving={saveMut.isPending}
            eventTypes={eventTypes}
            etId={etId}
            typeLabel={typeLabel}
            name={name}
            title={title}
            description={description}
            status={status}
            ownerId={ownerId}
            ownerHint={ownerHint}
            ownerOptions={owners.options(event ? event.owner_id : seed?.ownerId)}
            sunsetAt={sunsetAt}
            supersededBy={supersededBy}
            nameFormat={checks.nameFormat}
            generatedName={checks.generatedName}
            namingColumns={checks.namingColumns}
            namingFields={checks.namingFields}
            missingFieldLabels={checks.missingFieldLabels}
            repeatsSource={checks.repeatsSource}
            repeatsCreated={checks.repeatsCreated}
            duplicateOf={duplicateOf}
            typedName={checks.typedName}
            namesake={checks.namesake}
            duplicateResult={checks.duplicateResult}
            duplicateExclude={checks.duplicateExclude}
            duplicateMatchCount={checks.duplicateMatchCount}
            replaces={checks.replaces}
            replacesImpact={checks.replacesImpact}
            offConvention={checks.offConvention}
            nameConvention={checks.nameConvention}
            identityBlocks={checks.identityBlocks}
            identityTaken={checks.identityTaken}
            identityIsSource={checks.identityIsSource}
            submitted={submitted}
            shownErrors={shownErrors}
            onChangeEventType={value => void changeEventType(value)}
            onSetName={setName}
            onPatch={patch}
            onPatchLifecycle={patchLifecycle}
            onSetReplaces={checks.setReplaces}
            onFocusFormField={focusFormField}
          />

          {/* Deprecating, archiving or renaming a saved event names what
              depends on it (#257). A warning: Save stays as it was. */}
          {event && impactChanges.length > 0 && (
            <div className="mb-[18px]">
              <ImpactNotice slug={slug} branchId={branchId} changes={impactChanges} />
            </div>
          )}

          <TagsBreakdownsCard
            tags={tags}
            onTagsChange={next => patch({ tags: next })}
            tagInput={tagInput}
            onTagInputChange={setTagInput}
            onCommitTag={commitTag}
            breakdownOptions={checks.breakdownOptions}
            breakdownColumns={metricBreakdownColumns}
            onToggleBreakdown={toggleBreakdown}
            breakdownInput={breakdownInput}
            onBreakdownInputChange={setBreakdownInput}
            onCommitBreakdown={commitBreakdown}
          />

          <FieldValuesCard
            slug={slug}
            event={event}
            fields={sortedFields}
            typeLabel={typeLabel}
            eventTypeId={selectedEt?.id}
            nameFormat={checks.nameFormat}
            namingColumns={checks.namingColumns}
            copying={!!duplicateOf}
            fieldValues={fieldValues}
            onFieldValueChange={setFieldValue}
            variables={projectVariables}
            storedFieldValues={storedFieldValues}
            collectedBreakdownColumns={collectedBreakdownColumns}
            breakdownColumns={metricBreakdownColumns}
            coachStep={editFieldCoachStep}
            coachActive={editFieldCoachActive}
            errors={shownErrors}
          />

          <MetaFieldsCard
            eventId={event?.id}
            branchId={branchId}
            slug={slug}
            metaFields={metaFields}
            metaValues={metaValues}
            onMetaValuesChange={(id, next) =>
              setDraft(current => ({ ...current, metaValues: { ...current.metaValues, [id]: next } }))}
            variables={projectVariables}
          />
        </EvFormDisabledContext.Provider>
        </fieldset>

        {/* Read-only, outside the fieldset: where CI's check runs find the
            event, on main's terms (a branch copy asks with its main twin). */}
        {event && <EventCodeUsage slug={slug} eventId={event.main_event_id ?? event.id} />}

        {beforeActions}

        {saveMut.isError && (
          <div className="mb-[18px]">
            <ErrorState compact title="Could not save event" error={saveMut.error} />
          </div>
        )}

        <EventFormSaveBar
          formRef={formRef}
          isNew={isNew}
          canWrite={canWrite}
          editable={editable}
          cannotSave={cannotSave}
          isPending={saveMut.isPending}
          lockedReason={lockedReason}
          lockedAction={lockedAction}
          invalidJsonFieldLabels={checks.invalidJsonFieldLabels}
          invalidNumberFieldLabels={checks.invalidNumberFieldLabels}
          submitted={submitted}
          missingLabels={missingLabels}
          justCreated={justCreated}
          replaces={checks.replaces}
          activeBranchName={activeBranchName}
          onClose={onClose}
          onDuplicate={onDuplicate}
          onSaveAndAddAnother={() => attemptSave(false)}
        />
      </form>
    </PageContainer>
  )
}
