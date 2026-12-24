import { useId, useRef, useState } from 'react'
import { Plus, Save, X } from 'lucide-react'
import { Panel } from '@/components/settings/kit'
import type { FieldDefinition, Sensitivity } from '@/types'
import { SENSITIVITY_OPTIONS } from '@/types'
import { useUnsavedChangesGuard } from '@/hooks/useUnsavedChangesGuard'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/ui/icon-button'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import { PageBackLink } from '@/components/primitives/page-header'
import { FieldError } from '@/components/forms/FieldError'
import { SaveBar } from '@/components/forms/SaveBar'
import { attentionSummary, focusFirstInvalid } from '@/components/forms/validation'
import { useCanWriteProject } from '@/lib/permissions'
import { regexNotice, validateContract, type ContractErrors } from '../fieldContract'
import {
  FIELD_TYPES,
  PATTERN_FIELD_TYPES,
  RANGE_FIELD_TYPES,
  ROW_ICON_DANGER_CLASS,
  draftFromField,
  emptyDraft,
  type FieldDraft,
} from './eventTypeHelpers'
import { SField, SInput, SSelect } from './EventTypeFormPrimitives'

// ───────────────────── Field edit subpage (in-place view) ─────────────────────

interface FieldEditPageProps {
  field: FieldDefinition | null
  pending: boolean
  error: string | null
  onCancel: () => void
  onSubmit: (draft: FieldDraft) => void
  otherUnsaved: boolean
}

export function FieldEditPage({ field, pending, error, onCancel, onSubmit, otherUnsaved }: FieldEditPageProps) {
  const isEdit = !!field
  const [initialDraft] = useState<FieldDraft>(() => (field ? draftFromField(field) : emptyDraft()))
  const [draft, setDraft] = useState<FieldDraft>(initialDraft)
  const [enumInput, setEnumInput] = useState('')
  // Shown once a create was attempted with no name: Save used to do nothing at
  // all, with no word as to why.
  const [nameMissing, setNameMissing] = useState(false)
  // Cancel and "← Fields" threw a half-filled contract away without asking.
  // The page guard also covers leaving through the app (the sidebar, Back) and
  // reload; a successful save unmounts this page, so it needs no release.
  // A read-only visitor has nothing to lose, so the guard never arms for one.
  const canWrite = useCanWriteProject()
  const fieldDirty =
    JSON.stringify(draft) !== JSON.stringify(initialDraft) || enumInput.trim() !== ''
  const unsaved = useUnsavedChangesGuard(canWrite && (fieldDirty || otherUnsaved))
  // Cancel drops the field draft only, so only that draft is worth a question.
  const cancel = () => {
    // Not while saving: a late success would close whichever editor is open by then.
    if (pending) return
    if (fieldDirty) unsaved.requestLeave(onCancel)
    else onCancel()
  }
  const set = <K extends keyof FieldDraft>(key: K, value: FieldDraft[K]) =>
    setDraft((d) => ({ ...d, [key]: value }))

  const addEnum = () => {
    const v = enumInput.trim()
    if (v && !draft.enum_options.includes(v)) set('enum_options', [...draft.enum_options, v])
    setEnumInput('')
  }

  // Contract errors show as soon as something invalid is typed, and a required
  // one left blank shows once Save was tried.
  const [submitAttempted, setSubmitAttempted] = useState(false)
  const contractErrors = validateContract(draft)
  const contractError = (key: keyof ContractErrors): string | undefined =>
    submitAttempted || draft[key].trim() !== '' ? contractErrors[key] : undefined
  const requiredId = useId()
  const enumInputId = useId()
  const errorIdBase = useId()
  const errorId = (key: keyof ContractErrors) => `${errorIdBase}-${key}`

  // Only the contract inputs this type can use, plus any holding a value;
  // see RANGE_FIELD_TYPES.
  const showRegex = PATTERN_FIELD_TYPES.has(draft.field_type) || draft.contract_regex.trim() !== ''
  const showRange =
    RANGE_FIELD_TYPES.has(draft.field_type)
    || draft.contract_min_value.trim() !== ''
    || draft.contract_max_value.trim() !== ''

  const formRef = useRef<HTMLFormElement>(null)
  const submit = () => {
    setSubmitAttempted(true)
    const nameProblem = !isEdit && !draft.name.trim()
    if (nameProblem) setNameMissing(true)
    if (nameProblem || Object.keys(contractErrors).length > 0) {
      // After the render that marks them.
      requestAnimationFrame(() => {
        if (formRef.current) focusFirstInvalid(formRef.current)
      })
      return
    }
    // An option still in the box when Save is pressed was meant to be in the
    // list; it joins the chips, so a refused save shows what was sent.
    const pendingOption = draft.field_type === 'enum' ? enumInput.trim() : ''
    if (!pendingOption) {
      onSubmit(draft)
      return
    }
    const complete = draft.enum_options.includes(pendingOption)
      ? draft
      : { ...draft, enum_options: [...draft.enum_options, pendingOption] }
    setDraft(complete)
    setEnumInput('')
    onSubmit(complete)
  }
  // What blocks Save, in red next to it; the sticky bar keeps it
  // on screen from anywhere in the form.
  const blockingCount = submitAttempted
    ? Object.keys(contractErrors).length + (nameMissing ? 1 : 0)
    : 0

  const contractInput = (
    key: keyof ContractErrors,
    props: { placeholder?: string; decimal?: boolean } = {},
  ) => {
    const error = contractError(key)
    return (
      <>
        <SInput
          value={draft[key]}
          onChange={(v) => set(key, v)}
          // Mono only for the pattern: the rates and bounds are numbers.
          mono={!props.decimal}
          placeholder={props.placeholder}
          inputMode={props.decimal ? 'decimal' : undefined}
          invalid={!!error}
          describedBy={error ? errorId(key) : undefined}
        />
        <FieldError id={errorId(key)} message={error} />
      </>
    )
  }

  return (
    // A real form, so Enter in any input saves, as it does everywhere else.
    <form
      ref={formRef}
      className="max-w-[880px]"
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        if (!pending) submit()
      }}
    >
      {unsaved.dialog}
      {/* Back to the type's field list, through the same unsaved-changes
          check as Cancel: the editor is a section of the page, not a route. */}
      <div className="mb-3.5 flex">
        <PageBackLink label="Fields" onClick={cancel} />
      </div>
      {/* A section of the event type page, under its h1: a heading-size h2,
          not a second 19px page title. */}
      <h2 className="mb-[18px] text-heading font-semibold">
        {isEdit ? `Edit field · ${field.name}` : 'New field'}
      </h2>

      <Panel className="mb-3" title="Field" headingLevel={3}>
        {!isEdit && (
          <SField label="Name" hint="Matches the query column the scan populates.">
            <SInput
              value={draft.name}
              onChange={(v) => {
                set('name', v)
                if (v.trim()) setNameMissing(false)
              }}
              mono
              placeholder="e.g. order_id"
              invalid={nameMissing}
              describedBy={nameMissing ? 'field-name-error' : undefined}
            />
            <FieldError
              id="field-name-error"
              message={nameMissing ? 'A new field needs a name.' : null}
              announce
            />
          </SField>
        )}
        <SField label="Display name" optional>
          <SInput
            value={draft.display_name}
            onChange={(v) => set('display_name', v)}
          />
        </SField>
        <SField label="Type">
          <SSelect
            value={draft.field_type}
            onChange={(v) => set('field_type', v)}
            options={FIELD_TYPES.map((t) => ({ value: t, label: t }))}
          />
        </SField>
        <SField label="Sensitivity">
          <SSelect
            value={draft.sensitivity}
            onChange={(v) => set('sensitivity', v as Sensitivity)}
            options={SENSITIVITY_OPTIONS.map((o) => ({ value: o.value, label: o.label }))}
          />
        </SField>
        <SField label="Required" htmlFor={requiredId}>
          <div className="flex items-center gap-2.5">
            <Checkbox
              id={requiredId}
              checked={draft.is_required}
              onCheckedChange={(c) => set('is_required', c === true)}
            />
            <label htmlFor={requiredId} className="cursor-pointer text-body-sm text-fg-secondary">
              Must be present on every event
            </label>
          </div>
        </SField>
        <SField label="Description" optional last={draft.field_type !== 'enum'}>
          <SInput
            value={draft.description}
            onChange={(v) => set('description', v)}
          />
        </SField>
        {draft.field_type === 'enum' && (
          <SField label="Enum options" last htmlFor={enumInputId}>
            <div className="flex flex-col gap-2">
              <div className="flex max-w-[360px] gap-2">
                <Input
                  id={enumInputId}
                  className="mono"
                  value={enumInput}
                  placeholder="Type an option, press Enter"
                  onChange={(e) => setEnumInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      addEnum()
                    }
                  }}
                />
                <Button type="button" variant="outline" size="sm" onClick={addEnum}>
                  Add
                </Button>
              </div>
              {draft.enum_options.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {draft.enum_options.map((opt) => (
                    <span
                      key={opt}
                      className="mono inline-flex h-[22px] items-center gap-1.5 rounded-full bg-surface-hover pr-1.5 pl-2.5 text-caption"
                    >
                      {opt}
                      <IconButton
                        label={`Remove option ${opt}`}
                        tooltip="Remove option"
                        className={ROW_ICON_DANGER_CLASS}
                        onClick={() =>
                          set(
                            'enum_options',
                            draft.enum_options.filter((o) => o !== opt),
                          )
                        }
                      >
                        <X className="size-3" />
                      </IconButton>
                    </span>
                  ))}
                </div>
              )}
            </div>
          </SField>
        )}
      </Panel>

      <Panel
        className="mb-3"
        title="Data contract"
        subtitle="Quality rules tripl checks on every scan of this field."
        headingLevel={3}
      >
        <SField
          label="Max invalid share"
          hint="Share of values (0–1) allowed to break the rules below before the field is flagged."
        >
          {contractInput('contract_max_bad_rate', { decimal: true })}
        </SField>
        <SField
          label="Null share"
          hint="Max fraction allowed to be null (0–1). Leave empty for no rule."
          last={!showRegex && !showRange && draft.field_type !== 'enum'}
        >
          {contractInput('contract_required_max_null_rate', { decimal: true, placeholder: '—' })}
        </SField>
        {showRegex && (
          <SField label="Regex" hint="Values must match this pattern." last={!showRange}>
            {contractInput('contract_regex', { placeholder: 'e.g. ^[a-z0-9_]+$' })}
            {draft.contract_regex !== initialDraft.contract_regex && regexNotice(draft.contract_regex) && (
              <p className="mt-1 text-body-sm text-fg-tertiary">
                {regexNotice(draft.contract_regex)}
              </p>
            )}
          </SField>
        )}
        {showRange && (
          <>
            <SField label="Min">
              {contractInput('contract_min_value', { decimal: true, placeholder: '—' })}
            </SField>
            <SField label="Max" last>
              {contractInput('contract_max_value', { decimal: true, placeholder: '—' })}
            </SField>
          </>
        )}
        {draft.field_type === 'enum' && !showRegex && !showRange && (
          <p className="px-4 py-3 text-body-sm text-fg-tertiary">
            Values outside the enum options count as invalid.
          </p>
        )}
      </Panel>

      {/* Sticky, so Save and what blocks it stay in reach from the top of
          the form. */}
      <SaveBar
        status={attentionSummary(blockingCount)}
        statusTone="danger"
        onStatusClick={
          blockingCount > 0
            ? () => {
                if (formRef.current) focusFirstInvalid(formRef.current)
              }
            : undefined
        }
        error={error}
      >
        <Button type="button" variant="outline" size="sm" onClick={cancel} disabled={pending}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={pending}>
          {isEdit ? <Save className="size-3.5" /> : <Plus className="size-3.5" />}
          {isEdit ? 'Save' : 'Create field'}
        </Button>
      </SaveBar>
    </form>
  )
}
