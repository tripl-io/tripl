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

/** The one explanation of the "required by name" tag, wherever it is shown. */
export const REQUIRED_BY_NAME_HELP =
  "A field is required by name when the event's name is built from it. The event type leaves it optional."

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

/** Requirement of a spec row; the row already knows whether it names the event. */
export function rowRequirement(row: SpecRow): Requirement {
  return row.field.is_required ? 'required' : row.namesTheEvent ? 'by-name' : 'optional'
}

const WHOLE_TOKEN = /^\$\{([^}]+)\}$/

/**
 * Fills the tokens inside a parsed json template. A string that is exactly one
 * token and whose documented value is itself a JSON object or array becomes
 * that structure; any other token is replaced inside the string as plain text,
 * so no quote ever has to be escaped by hand (the old string-level replace put
 * `{"sports": []}` between the template's quotes and broke the JSON).
 */
function fillTemplate(node: unknown, documented: (name: string) => string | undefined): unknown {
  if (typeof node === 'string') {
    const whole = WHOLE_TOKEN.exec(node)
    if (whole) {
      const text = documented(whole[1] ?? '')
      if (text === undefined) return node
      const parsed = parseJsonValue(text)
      return typeof parsed === 'object' && parsed !== null ? parsed : text
    }
    return node.replace(TOKEN, (token, name: string) => documented(name) ?? token)
  }
  if (Array.isArray(node)) return node.map(item => fillTemplate(item, documented))
  if (typeof node === 'object' && node !== null) {
    return Object.fromEntries(
      Object.entries(node).map(([key, value]) => [key, fillTemplate(value, documented)]),
    )
  }
  return node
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
    const documented = (name: string) => row.contexts.find(c => c.variable_name === name)?.values[0]
    if (row.field.field_type === 'json') {
      // A template that is valid JSON is filled as structure; only one that is
      // not (a bare token as a value) is filled as text and parsed after.
      const template = parseJsonValue(row.value)
      if (typeof template === 'object' && template !== null) {
        payload[row.field.name] = fillTemplate(template, documented)
        continue
      }
    }
    const filled = row.value.replace(TOKEN, (token, name: string) => documented(name) ?? token)
    payload[row.field.name] = row.field.field_type === 'json' ? parseJsonValue(filled) : filled
  }
  return payload
}

/** Text that stays inside its table cell: no line break, and no bare `|`. */
function tableCell(text: string): string {
  return text
    .replace(/\s*[\r\n]+\s*/g, ' ')
    // An odd run of backslashes would escape the one added here, so it is evened out.
    .replace(/(\\*)\|/g, (_match, slashes: string) => `${slashes}${slashes.length % 2 ? '\\' : ''}\\|`)
}

/** A code span whose fence is longer than any run of backticks inside it. */
function codeSpan(text: string): string {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map(run => run.length))
  const fence = '`'.repeat(longest + 1)
  const pad = longest > 0 ? ' ' : ''
  return `${fence}${pad}${text}${pad}${fence}`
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
      const required = rowRequirement(row) === 'optional' ? '' : 'yes'
      const marks = row.namesTheEvent ? ' (names the event)' : ''
      lines.push(
        `| ${tableCell(codeSpan(row.field.name))}${marks} | ${row.field.field_type} | ${required} | ${row.value ? tableCell(codeSpan(row.value)) : ''} | ${tableCell(documented)} |`,
      )
    }
  }
  lines.push('', '```json', JSON.stringify(payload, null, 2), '```', '')
  return lines.join('\n')
}

