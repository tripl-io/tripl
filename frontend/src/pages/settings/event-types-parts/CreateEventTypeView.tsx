import { useId, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Panel } from '@/components/settings/kit'
import { eventTypesApi } from '@/api/eventTypes'
import { DEFAULT_ENTITY_COLOR } from '@/types'
import { PageContainer } from '@/components/primitives/page-container'
import { PageBackLink, PageHeader } from '@/components/primitives/page-header'
import { FieldError } from '@/components/forms/FieldError'
import { REQUIRED_MESSAGE, focusFirstInvalid } from '@/components/forms/validation'
import { getErrorMessage } from '@/lib/utils'
import { projectEventTypesKey, projectKey, projectsKey } from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { displayNameFrom } from './eventTypeHelpers'
import {
  ColorPicker,
  SaveFooter,
  SField,
  SInput,
  STextarea,
} from './EventTypeFormPrimitives'

// ─────────────────────── New event type (page-style) ───────────────────────

interface CreateEventTypeViewProps {
  slug: string
  branchId: string | null
  onDone: () => void
}

export function CreateEventTypeView({ slug, branchId, onDone }: CreateEventTypeViewProps) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [description, setDescription] = useState('')
  const [color, setColor] = useState(DEFAULT_ENTITY_COLOR)
  // Shown after a Create with no name: the submit used to do nothing at all.
  const [nameError, setNameError] = useState<string | null>(null)
  const nameId = useId()

  const createMut = useMutation({
    // Its error is rendered under the form.
    meta: SILENT_ERROR_META,
    mutationFn: () =>
      eventTypesApi.create(
        slug,
        { name: name.trim(), display_name: displayName.trim() || displayNameFrom(name), description, color },
        branchId,
      ),
    onSuccess: (created) => {
      qc.invalidateQueries({ queryKey: projectEventTypesKey(slug) })
      // The sidebar's event-type count reads the project summary.
      qc.invalidateQueries({ queryKey: projectKey(slug) })
      qc.invalidateQueries({ queryKey: projectsKey() })
      // A type is useful once it has fields, so it opens where they are
      // added rather than back on the list.
      if (created?.id) navigate(projectPath(currentOrgSlug(), slug, `/event-types/${created.id}?tab=settings`))
      else onDone()
    },
  })

  return (
    <PageContainer width="narrow" className="space-y-[18px]">
      <PageHeader
        back={<PageBackLink label="Event types" onClick={onDone} />}
        eyebrow="Plan · Event type"
        title="New event type"
      />
      {/* noValidate + an inline "Required": one validation pattern. */}
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          if (!name.trim()) {
            setNameError(REQUIRED_MESSAGE)
            const form = e.currentTarget
            requestAnimationFrame(() => focusFirstInvalid(form))
            return
          }
          createMut.mutate()
        }}
      >
        <Panel
          className="mb-3"
          title="General"
          footer={
            <SaveFooter onCancel={onDone} pending={createMut.isPending} submitLabel="Create type" />
          }
        >
          <SField
            label="Name"
            required
            hint="Lowercase letters, digits and _, used in queries and ingestion. Can't be changed later."
          >
            <SInput
              id={nameId}
              required
              value={name}
              onChange={(v) => {
                setName(v)
                if (v.trim()) setNameError(null)
              }}
              mono
              placeholder="e.g. checkout"
              invalid={!!nameError}
              describedBy={nameError ? `${nameId}-error` : undefined}
            />
            <FieldError inputId={nameId} message={nameError} />
          </SField>
          {/* Left empty, the type is shown under a name made from Name, and the
              placeholder says which. */}
          <SField label="Display name">
            <SInput
              value={displayName}
              onChange={setDisplayName}
              placeholder={name.trim() ? displayNameFrom(name) : 'e.g. Checkout'}
            />
          </SField>
          <SField label="Description">
            <STextarea value={description} onChange={setDescription} />
          </SField>
          <SField label="Color" last>
            <ColorPicker value={color} onChange={setColor} />
          </SField>
        </Panel>
        <p className="text-body-sm text-fg-tertiary">
          Next: add the fields every event of this type carries. The type opens on its settings once
          created.
        </p>
        {createMut.isError && (
          <p className="mt-2 text-body text-danger">
            {getErrorMessage(createMut.error)}
          </p>
        )}
      </form>
    </PageContainer>
  )
}
