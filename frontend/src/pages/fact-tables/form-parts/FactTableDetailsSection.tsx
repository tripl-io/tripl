import { examplePlaceholder } from '@/components/forms/placeholders'
import { Field, SCard, TextArea, TextInput } from '@/components/settings/kit'
import { errorAria, type FieldErrors } from '@/lib/fieldErrors'
import { ColorSwatches } from '@/pages/metrics/ColorSwatches'

interface FactTableDetailsSectionProps {
  isNew: boolean
  displayName: string
  name: string
  description: string
  color: string
  fieldErrors: FieldErrors
  onDisplayNameChange: (value: string) => void
  onNameChange: (value: string) => void
  onDescriptionChange: (value: string) => void
  onColorChange: (value: string) => void
}

export function FactTableDetailsSection({
  isNew,
  displayName,
  name,
  description,
  color,
  fieldErrors,
  onDisplayNameChange,
  onNameChange,
  onDescriptionChange,
  onColorChange,
}: FactTableDetailsSectionProps) {
  return (
    <SCard title="Details">
      <Field
        label="Display name"
        htmlFor="fact-display-name"
        required
        error={fieldErrors['fact-display-name']}
        announceError={false}
      >
        <TextInput
          id="fact-display-name"
          value={displayName}
          onChange={onDisplayNameChange}
          placeholder={examplePlaceholder('Orders')}
          aria-required
          {...errorAria(fieldErrors, 'fact-display-name')}
        />
      </Field>
      <Field
        label="Internal name"
        // After creation this row holds the name as text, not a control:
        // `false` names it as a group instead of pointing the label at a
        // generated id nothing carries.
        htmlFor={isNew ? 'fact-name' : false}
        required={isNew}
        hint={isNew ? 'Stable identifier used by fact metrics.' : "Can't be changed after creation."}
        error={isNew ? fieldErrors['fact-name'] : undefined}
        announceError={false}
      >
        {isNew ? (
          <TextInput
            id="fact-name"
            value={name}
            onChange={onNameChange}
            mono
            placeholder={examplePlaceholder('orders')}
            aria-required
            {...errorAria(fieldErrors, 'fact-name')}
          />
        ) : (
          <div className="mono text-body text-fg">
            {name}
          </div>
        )}
      </Field>
      <Field label="Description" htmlFor="fact-description">
        <TextArea
          id="fact-description"
          value={description}
          onChange={onDescriptionChange}
          rows={2}
          placeholder="What does this fact table represent?"
        />
      </Field>
      {/* Palette swatches plus a custom picker, as on the metric form.
          No single control for a <label>: the row names the group. */}
      <Field label="Color" htmlFor={false} last>
        <ColorSwatches value={color} onChange={onColorChange} inputId="fact-color" />
      </Field>
    </SCard>
  )
}
