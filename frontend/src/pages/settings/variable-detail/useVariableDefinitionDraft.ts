import { useState, type FormEvent } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { variablesApi } from '@/api/variables'
import { REQUIRED_MESSAGE, focusFirstInvalid } from '@/components/forms/validation'
import { useServerDraft } from '@/hooks/useServerDraft'
import { changedFields, mergeList, type RebaseOptions } from '@/lib/draftRebase'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { projectEventKey, projectEventsKey, variablesKey } from '@/lib/queryKeys'
import {
  sameSchema,
  schemaForType,
  schemaProblems,
  schemaToSave,
} from '@/lib/propertySchema'
import type { PropertySchema, Variable, VariableType } from '@/types'
import { isValidVariableName, VARIABLE_NAME_RULE_MESSAGE } from '../variablesShared'
import { invalidValuesFor, valueRuleFor } from '../variableValueValidation'
import { propertyWriteScope } from './propertyWriteScope'

interface VariableDefinition {
  name: string
  /** One field, because a type and its schema are only valid as a pair. */
  typing: { type: VariableType; schema: PropertySchema }
  description: string
  allowedValues: string[]
  bindings: string[]
}

type Typing = VariableDefinition['typing']

function toDefinition(variable: Variable): VariableDefinition {
  return {
    name: variable.name,
    typing: {
      type: variable.variable_type,
      // Always a fragment that agrees with the type (F23): a property with no
      // stored schema edits the type's default.
      schema: schemaForType(variable.variable_type, variable.json_schema),
    },
    description: variable.description,
    allowedValues: variable.allowed_values ?? [],
    bindings: variable.bindings ?? [],
  }
}

const sameTyping = (a: Typing, b: Typing) =>
  a.type === b.type && sameSchema(a.type, a.schema, b.schema)

const REBASE: RebaseOptions<VariableDefinition> = {
  merge: {
    // The editor leaves empty keys behind when a bound is cleared, which is
    // not an edit; plain equality would call it one.
    typing: (draft, base, next) => (sameTyping(draft, base) ? next : draft),
    // Accepting a drifted value adds to the stored list while this form is
    // open, so each side's additions and removals are kept.
    allowedValues: mergeList,
    bindings: mergeList,
  },
}

function toPayload({ name, typing, description, allowedValues, bindings }: VariableDefinition) {
  return {
    name,
    variable_type: typing.type,
    json_schema: schemaToSave(typing.type, typing.schema),
    description,
    allowed_values: allowedValues,
    bindings,
  }
}

type VariablePatch = Partial<ReturnType<typeof toPayload>>

interface DefinitionSave {
  sent: VariableDefinition
  base: VariableDefinition
  patch: VariablePatch
}

/**
 * The definition draft of ONE variable — name, type, description, documented
 * values and bindings — with its Save.
 *
 * Shared by the quick-edit dialog and the variable page, so the two
 * cannot disagree on what a valid edit is. The draft follows `variable`: a
 * field nobody edited here takes what a refetch brings, and Save sends only
 * what was edited. Mount the caller keyed by the variable id so a different
 * variable starts on a fresh draft.
 */
export function useVariableDefinitionDraft({
  slug,
  branchId,
  variable,
  canWrite,
  onSaved,
}: {
  slug: string
  branchId: string | null
  variable: Variable
  canWrite: boolean
  onSaved?: () => void
}) {
  const qc = useQueryClient()
  const { draft, base, setDraft, patch: edit, settle } = useServerDraft(variable, toDefinition, REBASE)
  const { name, description, allowedValues, bindings } = draft
  const { type, schema } = draft.typing
  // A type change carries the schema along the backend's mapping: kept when
  // it still agrees (number <-> integer), else reset to the new type's default.
  const setType = (next: VariableType) =>
    setDraft(current => ({
      ...current,
      typing: { type: next, schema: schemaForType(next, current.typing.schema) },
    }))
  const setSchema = (next: PropertySchema) =>
    setDraft(current => ({ ...current, typing: { ...current.typing, schema: next } }))
  // Inline, after Save was pressed, instead of `required` / `pattern` bubbles.
  const [submitted, setSubmitted] = useState(false)

  const valueRule = valueRuleFor(type)
  // Values already documented are not re-checked by the chip input when the
  // type changes, so the form names the ones the chosen type would refuse.
  // Saving is held only when THIS edit changed the type: a legacy
  // variable whose values never matched can still have its description fixed.
  const invalidValues = invalidValuesFor(type, allowedValues)
  const typeChangeBlocked = invalidValues.length > 0 && type !== base.typing.type

  // Legacy dotted names stay valid while unchanged; a NEW name must be dot-free
  // (bind data paths via bindings instead).
  const nameError = !name.trim()
    ? REQUIRED_MESSAGE
    : name === base.name || isValidVariableName(name)
      ? null
      : VARIABLE_NAME_RULE_MESSAGE
  const shownNameError = submitted ? nameError : null

  const schemaIssues = schemaProblems(schema)
  const patch: VariablePatch = changedFields(toPayload(draft), toPayload(base), [
    ['variable_type', 'json_schema'],
  ])
  const dirty = Object.keys(patch).length > 0

  const updateMut = useMutation({
    // Its error is rendered at the foot of the form.
    meta: SILENT_ERROR_META,
    scope: propertyWriteScope(slug, branchId),
    mutationFn: async ({ sent, base, patch }: DefinitionSave) => {
      const body = { ...patch }
      // The backend replaces a list whole, and this form may not have seen the
      // newest one: an accepted drift value reaches it only with the next
      // refetch, which can be late or fail. If the current list cannot be
      // read, the save fails rather than overwrite it.
      if (patch.allowed_values !== undefined || patch.bindings !== undefined) {
        const latest = (await variablesApi.list(slug, branchId)).find((v) => v.id === variable.id)
        if (latest) {
          const current = toDefinition(latest)
          if (patch.allowed_values !== undefined) {
            body.allowed_values = mergeList(sent.allowedValues, base.allowedValues, current.allowedValues)
          }
          if (patch.bindings !== undefined) {
            body.bindings = mergeList(sent.bindings, base.bindings, current.bindings)
          }
        }
      }
      return variablesApi.update(slug, variable.id, body, branchId)
    },
    onSuccess: (saved, { sent, patch }) => {
      settle(sent, toDefinition(saved))
      qc.invalidateQueries({ queryKey: variablesKey(slug, branchId) })
      // A rename re-points every stored `${old}` to `${new}` on the backend
      // (variable_service), so the events table and event detail would keep
      // showing the old token until their cache aged out.
      if (patch.name !== undefined) {
        qc.invalidateQueries({ queryKey: projectEventsKey(slug) })
        qc.invalidateQueries({ queryKey: projectEventKey(slug) })
      }
      onSaved?.()
    },
  })

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canWrite) return
    setSubmitted(true)
    if (nameError) {
      const form = event.currentTarget
      requestAnimationFrame(() => focusFirstInvalid(form))
      return
    }
    if (typeChangeBlocked || schemaIssues.length > 0) return
    // Nothing was edited: Save still closes the dialog, without a request.
    if (dirty) updateMut.mutate({ sent: draft, base, patch })
    else onSaved?.()
  }

  return {
    name,
    setName: (next: string) => edit({ name: next }),
    type,
    setType,
    schema,
    setSchema,
    schemaIssues,
    description,
    setDescription: (next: string) => edit({ description: next }),
    allowedValues,
    setAllowedValues: (next: string[]) => edit({ allowedValues: next }),
    bindings,
    setBindings: (next: string[]) => edit({ bindings: next }),
    valueRule,
    invalidValues,
    typeChangeBlocked,
    shownNameError,
    dirty,
    updateMut,
    handleSubmit,
  }
}

export type VariableDefinitionDraft = ReturnType<typeof useVariableDefinitionDraft>
