import { breakable } from '@/lib/breakable'
import { Chip } from '@/components/primitives/chip'
import { SensitivityChip } from '@/components/primitives/sensitivity-chip'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { VariableValueContextTrigger } from '@/components/variable-value-contexts'
import { countRequired, fieldRequirement } from '@/lib/eventSpec'
import { nameFormatBaseColumns } from '@/pages/events/utils'
import type { Event as TEvent, EventType, FieldDefinition } from '@/types'
import { FieldObservedValues } from '@/pages/events/FieldObservedValues'
import { SURFACE_CARD, SURFACE_STYLE } from './surface'

const EV_TH_CLASS = 'h-auto px-[14px] py-2 text-left micro-label text-[var(--fg-subtle)]'
const EV_TD_CLASS = 'px-[14px] py-[9px] text-body-sm align-middle'

export function EventFieldsTable({
  eventType,
  event,
  fieldDefMap,
}: {
  eventType: EventType | undefined
  event: TEvent
  fieldDefMap: Map<string, FieldDefinition>
}) {
  const fields = [...(eventType?.field_definitions ?? [])].sort((a, b) => a.order - b.order)
  const valueByField = new Map(event.field_values.map(fv => [fv.field_definition_id, fv]))
  // The same reading the Spec and the New event form use: a field the name is
  // built from counts even when the type leaves it optional.
  const naming = nameFormatBaseColumns(eventType?.event_name_format)
  const requiredCount = countRequired(fields, naming)
  // Hide the Sensitivity column when no field carries a sensitivity label —
  // otherwise it renders a "—" for every row, adding noise without signal.
  const showSensitivity = fields.some(f => (fieldDefMap.get(f.id) ?? f).sensitivity !== 'none')
  return (
    <div className={SURFACE_CARD} style={SURFACE_STYLE}>
      <div className="flex items-center gap-2 border-b px-4 py-3 border-border-subtle">
        <h2 className="m-0 flex-1 text-body-sm font-semibold">Fields</h2>
        <span className="tnum text-micro text-fg-tertiary">
          {fields.length} · {requiredCount} required
        </span>
      </div>
      {fields.length === 0 ? (
        <div className="px-4 py-7 text-center text-body-sm text-fg-tertiary">
          No fields defined.
        </div>
      ) : (
        // The field type is the least-read column; a phone keeps the name,
        // value and sensitivity.
        <Table aria-label="Fields">
          <TableHeader>
            <TableRow className="bg-bg-sunken hover:bg-bg-sunken">
              <TableHead scope="col" className={EV_TH_CLASS}>Field</TableHead>
              <TableHead scope="col" className={`${EV_TH_CLASS} hidden md:table-cell`}>Type</TableHead>
              <TableHead scope="col" className={EV_TH_CLASS}>Value</TableHead>
              {showSensitivity && <TableHead scope="col" className={EV_TH_CLASS}>Sensitivity</TableHead>}
            </TableRow>
          </TableHeader>
          <TableBody>
            {fields.map(field => {
              const fv = valueByField.get(field.id)
              const def = fieldDefMap.get(field.id) ?? field
              return (
                <TableRow key={field.id} className="border-border-subtle">
                  <TableCell className={EV_TD_CLASS}>
                    <span className="mono text-body-sm">{def.name}</span>
                    {fieldRequirement(def, naming) === 'required' && <span className="ml-[3px] text-danger">*</span>}
                    {fieldRequirement(def, naming) === 'by-name' && (
                      <span
                        className="ml-1.5 text-micro text-danger"
                        title="A field is required by name when the event's name is built from it. The event type leaves it optional."
                      >
                        required by name
                      </span>
                    )}
                  </TableCell>
                  <TableCell className={`${EV_TD_CLASS} hidden md:table-cell`}>
                    <Chip size="xs" variant="outline">{def.field_type}</Chip>
                  </TableCell>
                  <TableCell className={EV_TD_CLASS}>
                    <span className="mono inline-flex max-w-full items-start gap-1.5 text-caption text-fg-secondary">
                      <span className="min-w-0 break-words">{fv?.value ? breakable(fv.value) : '—'}</span>
                      {fv?.variable_values?.length ? (
                        <VariableValueContextTrigger contexts={fv.variable_values} />
                      ) : null}
                    </span>
                    {/* The stored value is the busiest row's; this says what
                        else the last scan saw, so it is not read as the only one. */}
                    <FieldObservedValues observed={fv?.observed_values} compact />
                  </TableCell>
                  {showSensitivity && (
                    <TableCell className={EV_TD_CLASS}><SensitivityChip value={def.sensitivity} /></TableCell>
                  )}
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}
    </div>
  )
}
