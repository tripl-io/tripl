/**
 * A JSON field value as rows of key → value, for the property grid that edits
 * the common case (F23): a flat object whose values are property references
 * (`${currency}`) or literals. The text stays the model — the grid reads rows
 * from it and writes it back — so the "Edit JSON" view and the grid can never
 * disagree about what is saved.
 *
 * Each row keeps its value as the JSON text it had (`raw`), so a value nobody
 * touched is written back byte for byte: a bare `${price}` stays bare, a nested
 * object keeps its tokens.
 */
import { indentTokens, jsonTokens } from './jsonTokens'

// Same grammar as jsonTemplate.ts: a token occupying a whole JSON value.
// eslint-disable-next-line no-control-regex -- the C0 range is excluded, never matched (see jsonTemplate.ts)
const TEMPLATE_VALUE_PATTERN = /"\$\{[^"\\}\x00-\x1f]+\}"|\$\{[^"\\}\x00-\x1f]+\}/g
// eslint-disable-next-line no-control-regex -- same exclusion
const WHOLE_TOKEN = /^"?\$\{([^"\\}\x00-\x1f]+)\}"?$/

export interface TemplateRow {
  key: string
  /** The value as JSON text, `${token}`s included. */
  raw: string
}

/** Whether `text` is JSON once every whole-value token stands for a value. */
function parsesAsTemplate(text: string): boolean {
  try {
    JSON.parse(text.replace(TEMPLATE_VALUE_PATTERN, '"__var__"'))
    return true
  } catch {
    return false
  }
}

/**
 * The rows of a JSON object template, or null when the text is not one the
 * grid can show (invalid JSON, an array or scalar at the top, a duplicated
 * key). An empty value is an object with no rows yet.
 */
export function parseTemplateRows(text: string): TemplateRow[] | null {
  if (!text.trim()) return []
  if (!parsesAsTemplate(text)) return null
  const tokens = jsonTokens(text)
  if (tokens[0] !== '{') return null
  const rows: TemplateRow[] = []
  let at = 1
  while (at < tokens.length - 1) {
    const key = tokens[at]!
    // A bare `${token}` where a key belongs: the check above let it stand for a string.
    if (!key.startsWith('"')) return null
    const start = at + 2
    let end = start
    for (let depth = 0; end < tokens.length - 1; end++) {
      const token = tokens[end]
      if (token === '{' || token === '[') depth++
      else if (token === '}' || token === ']') depth--
      else if (token === ',' && depth === 0) break
    }
    rows.push({ key: JSON.parse(key) as string, raw: indentTokens(tokens.slice(start, end)) })
    at = end + 1
  }
  // Two equal keys cannot both be saved; the text view is where to sort them out.
  if (new Set(rows.map(row => row.key)).size !== rows.length) return null
  return rows
}

/** The template text for `rows`, two-space indented like Format writes it. */
export function serializeTemplateRows(rows: TemplateRow[]): string {
  if (rows.length === 0) return ''
  const lines = rows.map(({ key, raw }) => {
    const value = (raw.trim() || '""').replace(/\n/g, '\n  ')
    return `  ${JSON.stringify(key)}: ${value}`
  })
  return `{\n${lines.join(',\n')}\n}`
}

/** The property a value refers to, when the whole value is one `${token}`. */
export function tokenOf(raw: string): string | null {
  const match = WHOLE_TOKEN.exec(raw.trim())
  return match ? match[1]! : null
}

/** `value` with the spaces around `text`, which JSON ignores and a cell must keep. */
function withSpacesOf(text: string, value: string): string {
  return /^\s*/.exec(text)![0] + value + /\s*$/.exec(text)![0]
}

/**
 * What a value cell shows: `${name}` for a reference, the text of a string
 * (quoted only where the bare text would read back as something else), and
 * any other JSON as written.
 */
export function cellText(raw: string): string {
  const token = tokenOf(raw)
  if (token !== null) return withSpacesOf(raw, `\${${token}}`)
  try {
    const value: unknown = JSON.parse(raw)
    if (typeof value === 'string') return cellToRaw(value) === raw ? value : raw
  } catch {
    // A nested value with tokens inside: shown as written.
  }
  return raw
}

/**
 * The JSON text for what was typed in a value cell: a `${name}` reference,
 * JSON when it reads as JSON (numbers, true, null, an object…), else a string.
 *
 * Spaces around a value stay in the row: the cell shows what comes back from
 * here, so trimming ate the space in `3 days` before `days` could be typed.
 * `serializeTemplateRows` leaves them out of the saved text.
 */
export function cellToRaw(text: string): string {
  const trimmed = text.trim()
  const token = tokenOf(trimmed)
  if (token !== null && trimmed.startsWith('$')) return withSpacesOf(text, `"\${${token}}"`)
  if (trimmed === '') return '""'
  if (/^[[{"\d-]|^(true|false|null)$/.test(trimmed)) {
    if (parsesAsTemplate(trimmed)) return text
    // Not JSON after all: a string that merely starts like it.
  }
  return JSON.stringify(text)
}

/** A problem with one row the grid can name, else null. */
export function rowProblem(rows: TemplateRow[], index: number): string | null {
  const row = rows[index]
  if (!row) return null
  if (!row.key.trim()) return 'Name the key.'
  if (rows.findIndex(other => other.key === row.key) !== index) return `${row.key} is already a key.`
  return null
}
