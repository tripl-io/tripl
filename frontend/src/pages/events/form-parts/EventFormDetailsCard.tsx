import { Fragment, useLayoutEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'
import { Loader2, Sparkles } from 'lucide-react'
import type {
  DuplicateCheckResult,
  Event as TEvent,
  EventType,
  FieldDefinition,
  ImpactChange,
} from '@/types'
import { aiApi } from '@/api/ai'
import { ImpactNotice } from '@/components/dependencies/ImpactNotice'
import { DuplicateHints, DuplicateLiveRegion } from '@/components/duplicates/DuplicateHints'
import { FieldError } from '@/components/forms/FieldError'
import { invalidAria } from '@/components/forms/validation'
import { Button } from '@/components/ui/button'
import { DateTimePicker } from '@/components/ui/date-time-picker'
import { useAiStatus } from '@/hooks/useAiStatus'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { EVENT_ATTRIBUTE_LABEL } from '@/lib/eventAttributes'
import { EVENT_STATUS_LABELS, EVENT_STATUSES, type EventStatus } from '@/lib/eventStatus'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import type { DuplicateSource } from '../duplicateEvent'
import type { EventDraft, EventLifecycle } from '../eventFormDraft'
import { EvField, EvInput, EvTextarea, SelectControl, SurfCard } from '../eventFormLayout'
import type { NameConvention } from '../eventNameConvention'
import { NoEventTypesNotice } from '../NoEventTypesNotice'
import { SuccessorPicker } from '../SuccessorPicker'
import type { IdentityHolder } from '../useEventIdentityProbe'
import type { GeneratedEventName } from './eventFormValidation'
import type { EventReplacement } from './useEventFormChecks'

export interface EventFormDetailsCardProps {
  slug: string
  branchId: string | null
  event: TEvent | null
  isNew: boolean
  editable: boolean
  isSaving: boolean
  eventTypes: EventType[]
  etId: string
  typeLabel: string
  name: string
  title: string
  description: string
  status: EventStatus
  ownerId: string
  ownerHint: string | undefined
  ownerOptions: { value: string; label: string }[]
  sunsetAt: string
  supersededBy: string
  nameFormat: string | null
  generatedName: GeneratedEventName | null
  namingColumns: ReadonlySet<string>
  namingFields: readonly FieldDefinition[]
  missingFieldLabels: readonly string[]
  repeatsSource: boolean
  repeatsCreated: boolean
  duplicateOf: DuplicateSource | undefined
  typedName: string
  namesake: IdentityHolder | null
  duplicateResult: DuplicateCheckResult | undefined
  duplicateExclude: ReadonlySet<string>
  duplicateMatchCount: number
  replaces: EventReplacement | null
  replacesImpact: readonly ImpactChange[]
  offConvention: boolean
  nameConvention: NameConvention | null
  identityBlocks: boolean
  identityTaken: IdentityHolder | null
  identityIsSource: boolean
  submitted: boolean
  shownErrors: Record<string, string>
  onChangeEventType: (nextId: string) => void
  onSetName: (next: string) => void
  onPatch: (next: Partial<EventDraft>) => void
  onPatchLifecycle: (next: Partial<EventLifecycle>) => void
  onSetReplaces: (next: EventReplacement | null) => void
  onFocusFormField: (id: string) => void
}

export function EventFormDetailsCard({
  slug,
  branchId,
  event,
  isNew,
  editable,
  isSaving,
  eventTypes,
  etId,
  typeLabel,
  name,
  title,
  description,
  status,
  ownerId,
  ownerHint,
  ownerOptions,
  sunsetAt,
  supersededBy,
  nameFormat,
  generatedName,
  namingColumns,
  namingFields,
  missingFieldLabels,
  repeatsSource,
  repeatsCreated,
  duplicateOf,
  typedName,
  namesake,
  duplicateResult,
  duplicateExclude,
  duplicateMatchCount,
  replaces,
  replacesImpact,
  offConvention,
  nameConvention,
  identityBlocks,
  identityTaken,
  identityIsSource,
  submitted,
  shownErrors,
  onChangeEventType,
  onSetName,
  onPatch,
  onPatchLifecycle,
  onSetReplaces,
  onFocusFormField,
}: EventFormDetailsCardProps) {
  const aiEnabled = useAiStatus(slug)
  // An answer that came back after the author went on writing: offered under the
  // box, because putting it in would erase what they typed.
  const [suggestion, setSuggestion] = useState<string | null>(null)
  const descriptionRef = useRef(description)
  useLayoutEffect(() => {
    descriptionRef.current = description
  }, [description])
  const aiDescribeMut = useMutation({
    meta: SILENT_ERROR_META,
    // The description as it was when asked, to tell whether it changed since.
    mutationFn: (_askedFor: string) => aiApi.describeEvent(slug, event!.id, branchId),
    onMutate: () => setSuggestion(null),
    onSuccess: (data, askedFor) => {
      if (descriptionRef.current === askedFor) onPatch({ description: data.description })
      else setSuggestion(data.description)
    },
  })

  return (
    <SurfCard title="Details">
      <EvField
        label={EVENT_ATTRIBUTE_LABEL.event_type_name}
        // A select with nothing to select is not a control, so the caption
        // names no control either (the `Field` escape hatch this repo uses
        // elsewhere for rows that hold prose).
        htmlFor={eventTypes.length === 0 ? undefined : 'form-event-type'}
        required
        hint={isNew ? undefined : "Can't be changed after creation."}
        last={false}
      >
        {eventTypes.length === 0 ? (
          <NoEventTypesNotice slug={slug} />
        ) : (
          <>
            <SelectControl
              id="form-event-type"
              value={etId}
              onChange={onChangeEventType}
              disabled={!isNew}
              ariaRequired
              {...invalidAria('form-event-type', shownErrors['form-event-type'])}
              options={[
                { value: '', label: 'Select type…' },
                ...eventTypes.map(et => ({ value: et.id, label: et.display_name })),
              ]}
            />
            <FieldError inputId="form-event-type" message={shownErrors['form-event-type']} />
          </>
        )}
      </EvField>

      <EvField
        label={EVENT_ATTRIBUTE_LABEL.name}
        htmlFor="form-name"
        required
        hint={
          generatedName ? (
            <>
              <span className="mono">generated by scan rule: {nameFormat}</span>
              {/* The box is read-only under a rule, and a duplicate is
                  where that bit: the name was the first thing to change,
                  with nothing saying where. Each field the rule reads is
                  one click away. */}
              {namingFields.length > 0 && (
                <span className="mt-[2px] block">
                  {/* Until every part is filled the box is empty: say which
                      rows write it, not how to change what is not there. */}
                  {generatedName.missing.length > 0 ? 'Filled in from' : 'Change it in'}{' '}
                  {namingFields.map((field, i) => (
                    <Fragment key={field.id}>
                      {i > 0 && ', '}
                      <button
                        type="button"
                        className="text-accent underline underline-offset-2"
                        onClick={() => onFocusFormField(`field-${field.id}`)}
                      >
                        {field.display_name}
                      </button>
                    </Fragment>
                  ))}
                  .
                </span>
              )}
              {/* The rule owns this box, so the analyst's wording has to go
                  somewhere the scan never reads. */}
              {/* The rule names columns this type has no row for: say
                  which, as plain text, rather than saying nothing. */}
              {namingFields.length === 0 && namingColumns.size > 0 && (
                <span className="mt-[2px] block">
                  Built from {[...namingColumns].join(', ')}, which have no row on this event to edit here.
                </span>
              )}
              <span className="mt-[2px] block">Your own wording goes in Title.</span>
            </>
          ) : undefined
        }
        notes={
          <>
            {generatedName && (
              // The name as it will be sent, filling in as the fields below
              // are typed; the parts still empty stay as `{field}`. The box
              // above is read-only here, so this says where it comes from.
              <p className="mt-1 text-body-sm text-fg-secondary" data-testid="name-preview" aria-live="polite">
                Name preview:{' '}
                <code className="mono">
                  {generatedName.name.split(/(\{[^}]+\})/).map((part, i) =>
                    generatedName.missing.some(key => part === `{${key}}`) ? (
                      <span key={i} className="text-fg-tertiary">{part}</span>
                    ) : (
                      <Fragment key={i}>{part}</Fragment>
                    ),
                  )}
                </code>
              </p>
            )}
            {generatedName && generatedName.missing.length > 0 && (
              // Muted until a Save attempt: on a fresh form red read as an
              // error nobody had made yet. It blocks Save, so then red.
              <p className={`mt-1 text-body-sm ${submitted ? 'text-(--danger)' : 'text-fg-tertiary'}`}>
                Fill field values for: {missingFieldLabels.join(', ')}
              </p>
            )}
            {generatedName && name.trim() !== '' && (
              // The typed name is kept in state (switching to a type with no
              // rule brings it back), so say plainly that it is not being used
              // rather than letting it vanish and reappear.
              <p className="mt-1 text-body-sm text-fg-tertiary">
                This event type names its events from the scan rule, so “{name.trim()}” is not used.
              </p>
            )}
            {repeatsSource && duplicateOf && (
              <p className="mt-1 text-body-sm text-(--danger)">
                This is the name of {duplicateOf.name}, the event you are duplicating. Change
                the name before saving.
              </p>
            )}
            {repeatsCreated && (
              <p className="mt-1 text-body-sm text-(--danger)">
                This form has just created “{typedName}”. Change at least the name before
                saving the next one.
              </p>
            )}
            {namesake && (
              <p className="mt-1 text-body-sm text-warning">
                An event of this type is already named “{namesake.name}”:{' '}
                <Link
                  to={projectPath(currentOrgSlug(), slug, `/monitoring/event/${namesake.id}`)}
                  className="underline underline-offset-2"
                >
                  open it
                </Link>
                . Creating another splits the events that match between the two.
              </p>
            )}
            {isNew && editable && (
              <DuplicateLiveRegion count={replaces ? 0 : duplicateMatchCount} />
            )}
            {isNew && editable && (
              <DuplicateHints
                slug={slug}
                name={generatedName ? generatedName.name : name}
                result={duplicateResult}
                exclude={duplicateExclude}
                // A scan rule writes the name: there is nothing to rename.
                onUseSuggestion={generatedName ? undefined : onSetName}
                onMarkReplacement={match =>
                  onSetReplaces({ event_id: match.event_id, name: match.name, eventTypeId: etId })}
                replacement={replaces}
                onClearReplacement={() => onSetReplaces(null)}
                disabled={isSaving}
              />
            )}
            {replaces && (
              <ImpactNotice slug={slug} branchId={branchId} changes={replacesImpact} />
            )}
            {offConvention && nameConvention && (
              // A pointer, not a block: the name must be what the app
              // sends, whatever the other events look like.
              <p className="mt-1 text-body-sm text-warning">
                Other {typeLabel} events look like “{nameConvention.example}”.
              </p>
            )}
            {identityBlocks && identityTaken && identityIsSource && (
              <p className="mt-1 text-body-sm text-(--danger)" role="alert">
                These values name {identityTaken.name}, the event you are duplicating.
                Change a field the name is built from before saving.
              </p>
            )}
            {identityBlocks && identityTaken && !identityIsSource && (
              <p className="mt-1 text-body-sm text-(--danger)" role="alert">
                An event already answers to this name and would take every scan update:{' '}
                <Link
                  to={projectPath(currentOrgSlug(), slug, `/monitoring/event/${identityTaken.id}`)}
                  className="underline underline-offset-2"
                >
                  open it instead
                </Link>
                .
              </p>
            )}
          </>
        }
      >
        {/* readOnly, not disabled: a disabled input cannot be focused,
            selected or copied — so the name you are about to create could
            not be lifted into a ticket — and it is skipped by constraint
            validation, which made the `required` mark a promise the browser
            never kept. readOnly keeps both, and agrees with the ARIA
            already declared here. */}
        <EvInput
          id="form-name"
          className="read-only:opacity-70"
          // While a field the rule reads is empty the preview would be the
          // raw `{category}:{action}:{label}` template, which reads as a
          // value someone typed; show it as the placeholder instead.
          value={generatedName ? (generatedName.missing.length > 0 ? '' : generatedName.name) : name}
          onChange={e => onSetName(e.target.value)}
          // No example to offer once the rule writes this box.
          // Not a fixed sample either: "e.g. checkout:completed" suggested
          // a convention next to catalogs that use another one. A
          // name of this type's own is the example when its events agree
          // on a style; otherwise the one rule that holds everywhere.
          placeholder={
            generatedName
              ? generatedName.missing.length > 0 ? generatedName.name : undefined
              : nameConvention
                ? `e.g. ${nameConvention.example}`
                : 'The exact name the app sends'
          }
          aria-required
          readOnly={!!generatedName}
          aria-readonly={generatedName ? 'true' : undefined}
          {...invalidAria('form-name', shownErrors['form-name'])}
        />
        <FieldError inputId="form-name" message={shownErrors['form-name']} />
      </EvField>

      {/* The name is the scan identity and, under a rule, not the author's
          to write; the title is the human label, and the event has room for
          exactly this split now — production had analysts' wording jammed
          into names that could never match a scan. */}
      <EvField
        label={EVENT_ATTRIBUTE_LABEL.title}
        htmlFor="form-title"
        hint="Shown beside the identity in lists and the diff. Never part of the name a scan matches on."
      >
        <EvInput
          id="form-title"
          value={title}
          onChange={e => onPatch({ title: e.target.value })}
          maxLength={500}
          placeholder="Human-readable label, e.g. Tap on a model card"
        />
      </EvField>

      <EvField
        label={EVENT_ATTRIBUTE_LABEL.description}
        htmlFor="form-description"
        notes={
          aiDescribeMut.isError ? (
            <p className="mt-1 text-caption text-danger">
              {aiDescribeMut.error instanceof Error ? aiDescribeMut.error.message : 'AI unavailable'}
            </p>
          ) : undefined
        }
      >
        <EvTextarea
          id="form-description"
          rows={2}
          value={description}
          onChange={e => onPatch({ description: e.target.value })}
          placeholder="What does this event represent?"
        />
        {!isNew && aiEnabled && (
          <button
            type="button"
            onClick={() => aiDescribeMut.mutate(description)}
            disabled={aiDescribeMut.isPending}
            className="mt-[6px] inline-flex items-center gap-[5px] text-caption text-fg-subtle transition-colors hover:text-accent"
          >
            {aiDescribeMut.isPending
              ? <Loader2 className="animate-spin" size={12} aria-hidden="true" />
              : <Sparkles size={12} aria-hidden="true" />}
            Suggest with AI
          </button>
        )}
        {suggestion !== null && (
          <div role="status" className="mt-2 rounded-md border bg-(--surface) p-3 text-body-sm">
            <p className="text-caption text-fg-tertiary">
              The description changed while this was being written, so yours was kept.
            </p>
            <p className="mt-1 whitespace-pre-wrap">{suggestion}</p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              <Button
                type="button"
                size="xs"
                variant="outline"
                onClick={() => {
                  onPatch({ description: suggestion })
                  setSuggestion(null)
                }}
              >
                Use suggestion
              </Button>
              <Button type="button" size="xs" variant="ghost" onClick={() => setSuggestion(null)}>
                Dismiss
              </Button>
            </div>
          </div>
        )}
      </EvField>

      <EvField label={EVENT_ATTRIBUTE_LABEL.status} htmlFor="form-status">
        <SelectControl
          id="form-status"
          value={status}
          onChange={v => onPatchLifecycle({ status: v as EventStatus })}
          options={EVENT_STATUSES.map(s => ({ value: s, label: EVENT_STATUS_LABELS[s] }))}
        />
      </EvField>

      <EvField
        label={EVENT_ATTRIBUTE_LABEL.owner_id}
        htmlFor="form-owner"
        hint={ownerHint}
        last={status !== 'deprecated'}
      >
        <SelectControl
          id="form-owner"
          value={ownerId}
          onChange={next => onPatch({ ownerId: next })}
          options={ownerOptions}
        />
      </EvField>

      {status === 'deprecated' && (
        <EvField
          label={EVENT_ATTRIBUTE_LABEL.sunset_at}
          htmlFor="form-sunset"
          hint="When this event stops being supported, in your local time."
          last={isNew}
        >
          <DateTimePicker
            id="form-sunset"
            label={EVENT_ATTRIBUTE_LABEL.sunset_at}
            value={sunsetAt}
            onChange={next => onPatchLifecycle({ sunsetAt: next })}
            clearable
          />
        </EvField>
      )}

      {/* Not offered while creating: `EventCreate` does not accept a
          successor — a brand-new event has no predecessor to name — so the
          control would quietly discard the choice. */}
      {status === 'deprecated' && event && (
        <SuccessorPicker
          slug={slug}
          branchId={branchId}
          eventId={event.id}
          value={supersededBy}
          onChange={next => onPatchLifecycle({ supersededBy: next })}
          eventTypes={eventTypes}
        />
      )}
    </SurfCard>
  )
}
