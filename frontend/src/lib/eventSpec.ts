import type { Event, EventFieldVariableValue, FieldDefinition } from '@/types'

const TOKEN = /\$\{([^}]+)\}/g

export interface SpecRow {
  field: FieldDefinition
  value: string
  namesTheEvent: boolean
  contexts: EventFieldVariableValue[]
}

/**
 * Whether a value must be sent, from the one place every surface reads.
 * `required` is the type's own flag; `by-name` is a field the type leaves
 * optional but the scan rule builds the event name from, so an empty value
 * gives a name that never matches. The Fields table, the Spec and the New
 * event form each had their own reading (two, three and three "required"),
 * which is how the same event showed 2 required in one place and 3 in another.
 */
export type Requirement = 'required' | 'by-name' | 'optional'

export function fieldRequirement(
  field: Pick<FieldDefinition, 'name' | 'is_required'>,
  namingColumns: ReadonlySet<string>,
): Requirement {
  if (field.is_required) return 'required'
  return namingColumns.has(field.name) ? 'by-name' : 'optional'
}

export function countRequired(
  fields: readonly Pick<FieldDefinition, 'name' | 'is_required'>[],
  namingColumns: ReadonlySet<string>,
): number {
  return fields.filter(field => fieldRequirement(field, namingColumns) !== 'optional').length
}

/** The identity a scan matches on: `source_name` where the row has one, else the name. */
export function specIdentity(event: Pick<Event, 'name' | 'source_name'>): string {
  return event.source_name || event.name
}

/**
 * A json field's text as structure, so the payload is serialised once. A value
 * saved as a JSON string of JSON (`"{\"a\":1}"`) parses to a string; one more
 * parse unwraps it, instead of printing the inner object escaped inside quotes.
 * Text that is not JSON once filled (a template still in it) stays as text.
 */
export function parseJsonValue(text: string): unknown {
  let outer: unknown
  try {
    outer = JSON.parse(text)
  } catch {
    return text
  }
  if (typeof outer !== 'string') return outer
  try {
    const inner: unknown = JSON.parse(outer)
    // Only structure is unwrapped: `"5"` is a string someone meant.
    if (typeof inner === 'object' && inner !== null) return inner
  } catch {
    // A plain quoted string.
  }
  return outer
}

/**
 * The example payload: field values with every `${variable}` token replaced by
 * the first documented value the event knows for it, or left as the token when
 * none is documented — a developer then sees exactly what is still open.
 */
export function buildExamplePayload(rows: SpecRow[]): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  for (const row of rows) {
    if (!row.value) continue
    const filled = row.value.replace(TOKEN, (token, name: string) => {
      const context = row.contexts.find(c => c.variable_name === name)
      return context?.values[0] ?? token
    })
    payload[row.field.name] = row.field.field_type === 'json' ? parseJsonValue(filled) : filled
  }
  return payload
}

export function buildSpecMarkdown({
  identity,
  title,
  eventTypeName,
  description,
  rule,
  rows,
  payload,
}: {
  identity: string
  title: string
  eventTypeName: string | undefined
  description: string
  rule: string | null | undefined
  rows: SpecRow[]
  payload: Record<string, unknown>
}): string {
  const lines: string[] = [`## ${identity}`]
  if (title) lines.push('', title)
  if (eventTypeName) lines.push('', `Event type: ${eventTypeName}`)
  if (rule) lines.push(`Named by scan rule: \`${rule}\``)
  if (description) lines.push('', description)
  if (rows.length > 0) {
    lines.push('', '| Field | Type | Required | Value | Documented values |', '| --- | --- | --- | --- | --- |')
    for (const row of rows) {
      const documented = row.contexts
        .map(c => `${c.variable_name}: ${c.values.slice(0, 10).join(', ')}`)
        .join('; ')
      const requirement = fieldRequirement(row.field, row.namesTheEvent ? new Set([row.field.name]) : new Set())
      const required = requirement === 'required' ? 'yes' : requirement === 'by-name' ? 'yes' : ''
      const marks = row.namesTheEvent ? ' (names the event)' : ''
      lines.push(
        `| \`${row.field.name}\`${marks} | ${row.field.field_type} | ${required} | ${row.value ? `\`${row.value}\`` : ''} | ${documented} |`,
      )
    }
  }
  lines.push('', '```json', JSON.stringify(payload, null, 2), '```', '')
  return lines.join('\n')
}

