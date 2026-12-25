import { useState, type Dispatch, type RefObject, type SetStateAction } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import type { Event as TEvent, EventMutationResponse, FieldDefinition, MetaFieldDefinition } from '@/types'
import { eventsApi } from '@/api/events'
import { focusFirstInvalid } from '@/components/forms/validation'
import type { ScenarioStepId } from '@/demo/scenarioModel'
import { SCENARIO_SEEDED } from '@/demo/scenarioSeeded'
import { useRequestScope, type RequestTicket } from '@/hooks/useRequestScope'
import { createWithCopiedOwner } from '@/lib/createWithCopiedOwner'
import { rebaseDraft, type RebaseOptions } from '@/lib/draftRebase'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import {
  branchEventIdentityProbesKey,
  branchEventsKey,
  eventKey,
  eventTagsKey,
  projectEventKey,
  projectHealthRootKey,
} from '@/lib/queryKeys'
import type { EventSeed } from '../duplicateEvent'
import {
  eventPayload,
  eventToDraft,
  eventUpdatePatch,
  replacesSets,
  type EventDraft,
  type EventUpdatePatch,
} from '../eventFormDraft'
import type { CreatedIdentity } from '../useEventIdentityProbe'
import { computeRequiredErrors, type GeneratedEventName } from './eventFormValidation'
import type { EventReplacement } from './useEventFormChecks'

export function useEventFormSave({
  slug,
  branchId,
  event,
  seed,
  etId,
  eventTypesCount,
  name,
  sortedFields,
  fieldValues,
  generatedName,
  namingColumns,
  namingFieldIds,
  identityBlocks,
  repeatsCreated,
  repeatsSource,
  invalidJsonFieldLabels,
  invalidNumberFieldLabels,
  replaces,
  setReplaces,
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
  releaseUnsaved,
  editedFieldValue,
  notifyStepCompleted,
  onCreated,
  onClose,
  focusFormField,
  formRef,
}: {
  slug: string
  branchId: string | null
  event: TEvent | null
  seed: EventSeed | undefined
  etId: string
  eventTypesCount: number
  name: string
  sortedFields: readonly FieldDefinition[]
  fieldValues: Record<string, string>
  generatedName: GeneratedEventName | null
  namingColumns: ReadonlySet<string>
  namingFieldIds: readonly string[]
  identityBlocks: boolean
  repeatsCreated: boolean
  repeatsSource: boolean
  invalidJsonFieldLabels: readonly string[]
  invalidNumberFieldLabels: readonly string[]
  replaces: EventReplacement | null
  setReplaces: Dispatch<SetStateAction<EventReplacement | null>>
  draftToSend: EventDraft
  draftSnapshot: string
  base: EventDraft
  updatePatch: EventUpdatePatch | null
  payloadOptions: { metaFields: readonly MetaFieldDefinition[]; numberFieldIds: ReadonlySet<string> }
  rebaseOptions: RebaseOptions<EventDraft>
  effectiveTags: string[]
  effectiveBreakdownColumns: string[]
  patch: (next: Partial<EventDraft>) => void
  setTagInput: (value: string) => void
  setBreakdownInput: (value: string) => void
  setSavedSnapshot: (snapshot: string) => void
  setCreatedHere: Dispatch<SetStateAction<CreatedIdentity[]>>
  setJustCreated: (name: string | null) => void
  settle: (sent: EventDraft, written: EventDraft) => void
  releaseUnsaved: () => void
  editedFieldValue: string
  notifyStepCompleted: (step: ScenarioStepId) => void
  onCreated?: (created: EventMutationResponse, isOpen: () => boolean) => Promise<boolean | void> | boolean | void
  onClose: () => void
  focusFormField: (id: string) => void
  formRef: RefObject<HTMLFormElement | null>
}) {
  const qc = useQueryClient()
  // Expires when the form unmounts: the save outlives it, and its answer must
  // not navigate a reader who has already gone somewhere else.
  const saveScope = useRequestScope('save')
  // `sent` and `snapshot` are the draft as this save SENT it, carried in the
  // variables: the form may have been edited while the request was in flight,
  // and storing the snapshot of whatever render answers would mark those edits
  // as saved.
  const saveMut = useMutation<
    // `written` is the draft as it reached the server.
    { saved: EventMutationResponse; written: EventDraft },
    unknown,
    {
      closeAfterSave: boolean
      snapshot: string
      sent: EventDraft
      base: EventDraft
      update: EventUpdatePatch | null
      ticket: RequestTicket
    }
  >({
    meta: SILENT_ERROR_META,
    mutationFn: async ({ sent, base: sentBase, update }) => {
      if (event) {
        let stored = event
        let written = sent
        let body = update ?? {}
        // The server replaces these sets whole, so what goes out has to be built
        // on the event as it is now: nothing refreshes an open form, and a set
        // built on the copy it holds would undo what a colleague saved since.
        // If the event cannot be read, the save fails and the draft stays.
        if (replacesSets(body)) {
          stored = await qc.fetchQuery({
            queryKey: eventKey(slug, branchId, event.id),
            queryFn: () => eventsApi.get(slug, event.id, branchId),
            staleTime: 0,
          })
          const current = eventToDraft(stored)
          written = rebaseDraft(sent, sentBase, current, rebaseOptions)
          body = eventUpdatePatch(written, current, payloadOptions)
        }
        // Nothing to write: Save closes the form, as it does after a change.
        if (Object.keys(body).length === 0) return { saved: { ...stored, warnings: [] }, written }
        return { saved: await eventsApi.update(slug, event.id, body, branchId), written }
      }
      return createWithCopiedOwner(
        body => eventsApi.create(slug, body, branchId),
        {
          ...eventPayload(sent, { ...payloadOptions, stored: null }),
          // A duplicate inherits the source's presence threshold (F23).
          // Create only: on an update the properties grid owns it, and
          // sending it from here would overwrite what the grid saved.
          ...(seed?.requiredPresenceThreshold != null
            ? { required_presence_threshold: seed.requiredPresenceThreshold }
            : {}),
        },
        seed?.ownerId,
      ).then(({ created, ownerDropped }) => {
        if (ownerDropped) {
          toast.success("The source's owner is no longer a member of this project, so it is not copied.")
        }
        return { saved: created, written: sent }
      })
    },
    onSuccess: async ({ saved, written }, { closeAfterSave, snapshot, sent, ticket }) => {
      // The draft is saved: nothing below may be stopped by the leave guard,
      // including a caller that navigates to the created event.
      releaseUnsaved()
      setSavedSnapshot(snapshot)
      if (event) settle(sent, written)
      qc.invalidateQueries({ queryKey: branchEventsKey(slug, branchId) })
      qc.invalidateQueries({ queryKey: eventTagsKey(slug, branchId) })
      if (event) qc.invalidateQueries({ queryKey: projectEventKey(slug) })
      // Health scores the main plan: its documentation component reads the
      // description and owner edited right here, and status moves the rest.
      if (branchId === null) qc.invalidateQueries({ queryKey: projectHealthRootKey(slug) })
      if (!event) {
        // The name just created is no longer free: a probe that answered "not
        // taken" a moment ago must ask again.
        qc.invalidateQueries({ queryKey: branchEventIdentityProbesKey(slug, branchId) })
        if (saved.id && saved.name) {
          setCreatedHere(current => [
            ...current,
            { id: saved.id, name: saved.name, eventTypeId: saved.event_type_id },
          ])
        }
        // The event this one was marked to replace is retired now that its
        // successor exists. A failure leaves the new event in place and says
        // what is left to do; it never undoes the create.
        if (replaces && saved.id) {
          const replaced = replaces
          setReplaces(null)
          try {
            await eventsApi.update(
              slug,
              replaced.event_id,
              { status: 'deprecated', superseded_by_event_id: saved.id },
              branchId,
            )
            toast.success(`Deprecated ${replaced.name}; ${saved.name} replaces it.`)
          } catch (err) {
            const reason = err instanceof Error ? ` ${err.message}` : ''
            toast.error(
              `Created ${saved.name}, but could not deprecate ${replaced.name}. Set its successor from its own page.${reason}`,
            )
          }
          qc.invalidateQueries({ queryKey: projectEventKey(slug) })
        }
      }
      // Direct scenario completion — inert unless the demo's edit-event chapter
      // is sitting on exactly this step (the reducer drops everything else).
      // A save may be the mutation that lands one of the coached field states;
      // notify only states the persisted value actually satisfies. The reducer
      // drops out-of-order notices, so neither step can be skipped accidentally.
      if (editedFieldValue.trim() === SCENARIO_SEEDED.editedFieldValue) {
        notifyStepCompleted('edit-event/set-value')
      }
      if (editedFieldValue.trim() === SCENARIO_SEEDED.editedFieldToken) {
        notifyStepCompleted('edit-event/set-token')
      }
      notifyStepCompleted('edit-event/save')
      // Whatever has to happen with the event now that it EXISTS — today, the
      // discussion note drafted while it was being authored. Awaited, so the
      // form does not close out from under a post that is still in flight, and
      // able to veto the close: if the caller has already landed the author
      // somewhere else because that post failed, stepping back through history
      // on top of it would undo the recovery.
      const closeAfterCreate = event ? true : ((await onCreated?.(saved, ticket.isCurrent)) ?? true)
      if (!ticket.isCurrent()) return
      if (closeAfterSave && closeAfterCreate) {
        onClose()
        return
      }
      if (!closeAfterCreate) return
      // Keeping the entered values is the point of this button, not an
      // oversight: it exists to author a RUN of similar events by changing one
      // field between saves, and the docs say so
      // (website/docs/use/feature-reference.md, "keeps the entered form values
      // in place for the next one"). What was missing is any sign that a save
      // happened — so pressing it again looked like the next step, and on a
      // rule-governed type the retained values regenerate the same name, which
      // is the scan identity. Say what was created, and put the
      // cursor on the field the next event most likely differs in.
      setJustCreated(saved.name)
      if (namingFieldIds[0] !== undefined) focusFormField(`field-${namingFieldIds[0]}`)
      else formRef.current?.querySelector<HTMLElement>('[id^="field-"]')?.focus()
    },
  })

  // One answer for both buttons and the keyboard submit path. The disable
  // expression was already written out twice; a third copy for the identity
  // check is how the two would start disagreeing.
  const cannotSave =
    saveMut.isPending
    || (generatedName?.missing.length ?? 0) > 0
    || identityBlocks
    || repeatsCreated
    || repeatsSource
    || invalidJsonFieldLabels.length > 0
    || invalidNumberFieldLabels.length > 0

  const save = (closeAfterSave: boolean) => {
    // What is left in the chip inputs becomes chips now, so the form shows what
    // was sent.
    patch({ tags: effectiveTags, metricBreakdownColumns: effectiveBreakdownColumns })
    setTagInput('')
    setBreakdownInput('')
    saveMut.mutate({
      closeAfterSave,
      snapshot: draftSnapshot,
      sent: draftToSend,
      base,
      update: updatePatch,
      ticket: saveScope.begin(),
    })
  }

  // Required rows, validated by the form rather than by browser bubbles:
  // the form is `noValidate`, a refused Save marks every empty row with
  // "Required", names them beside the button and focuses the first. Shown only
  // once Save has been pressed, never while an empty form is being filled in.
  const [submitted, setSubmitted] = useState(false)
  const { requiredErrors, missingLabels } = computeRequiredErrors({
    etId,
    eventTypesCount,
    generatedName,
    name,
    sortedFields,
    namingColumns,
    fieldValues,
  })
  const shownErrors: Record<string, string> = submitted ? requiredErrors : {}

  const attemptSave = (closeAfterSave: boolean) => {
    if (missingLabels.length > 0) {
      setSubmitted(true)
      // After the render that marks the rows invalid.
      requestAnimationFrame(() => {
        if (formRef.current) focusFirstInvalid(formRef.current)
      })
      return
    }
    if (cannotSave) return
    save(closeAfterSave)
  }

  return {
    saveMut,
    cannotSave,
    submitted,
    shownErrors,
    missingLabels,
    attemptSave,
  }
}
