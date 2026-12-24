import { describe, expect, it } from 'vitest'
import type { FieldDefinition } from '@/types'
import { buildExamplePayload, buildSpecMarkdown, countRequired, fieldRequirement, parseJsonValue, type SpecRow } from './eventSpec'

const row = (name: string, field_type: string, value: string): SpecRow => ({
  field: { id: name, name, field_type, is_required: false } as unknown as FieldDefinition,
  value,
  namesTheEvent: false,
  contexts: [],
})

describe('parseJsonValue', () => {
  it('parses an object, an array and an empty object once', () => {
    expect(parseJsonValue('{"a":1}')).toEqual({ a: 1 })
    expect(parseJsonValue('[1,2]')).toEqual([1, 2])
    expect(parseJsonValue('{}')).toEqual({})
  })
  it('unwraps a JSON string that holds JSON', () => {
    expect(parseJsonValue(JSON.stringify('{"sports":[],"type":"x"}'))).toEqual({ sports: [], type: 'x' })
  })
  it('keeps a quoted plain string and non-JSON text', () => {
    expect(parseJsonValue('"5"')).toBe('5')
    expect(parseJsonValue('${x}')).toBe('${x}')
  })
})

describe('buildExamplePayload', () => {
  it('serialises a nested json field once', () => {
    const payload = buildExamplePayload([row('extra', 'json', JSON.stringify('{"type":"a"}'))])
    expect(JSON.parse(JSON.stringify(payload))).toEqual({ extra: { type: 'a' } })
    expect(JSON.stringify(payload)).not.toContain('\\"')
  })

  it('inserts a documented json value as structure into a token inside a template', () => {
    const r: SpecRow = {
      ...row('extra', 'json', '{"extra":"${extra}","tag":"v-${v}"}'),
      contexts: [
        { variable_name: 'extra', values: ['{"sports":[],"type":"x"}'] },
        { variable_name: 'v', values: ['2'] },
      ] as unknown as SpecRow['contexts'],
    }
    const payload = buildExamplePayload([r])
    expect(JSON.parse(JSON.stringify(payload))).toEqual({
      extra: { extra: { sports: [], type: 'x' }, tag: 'v-2' },
    })
  })

  it('keeps an undocumented token and a non-json documented value as text', () => {
    const r: SpecRow = {
      ...row('extra', 'json', '{"a":"${a}","b":"${b}"}'),
      contexts: [{ variable_name: 'a', values: ['5'] }] as unknown as SpecRow['contexts'],
    }
    expect(buildExamplePayload([r])).toEqual({ extra: { a: '5', b: '${b}' } })
  })
})

describe('required-ness', () => {
  const fields = [
    { name: 'category', is_required: true },
    { name: 'action', is_required: true },
    { name: 'label', is_required: false },
    { name: 'extra', is_required: false },
  ]
  const naming = new Set(['category', 'action', 'label'])
  it('counts a field the name is built from even when the type leaves it optional', () => {
    expect(fieldRequirement(fields[2]!, naming)).toBe('by-name')
    expect(fieldRequirement(fields[3]!, naming)).toBe('optional')
    expect(countRequired(fields, naming)).toBe(3)
    expect(countRequired(fields, new Set())).toBe(2)
  })
})

describe('buildSpecMarkdown table', () => {
  const tableRow = (r: SpecRow): string => {
    const markdown = buildSpecMarkdown({
      identity: 'x', title: '', eventTypeName: undefined, description: '', rule: null, rows: [r], payload: {},
    })
    const lines = markdown.split('\n')
    const divider = lines.findIndex(line => line.startsWith('| ---'))
    // One line per field: the table ends right after it.
    expect(lines[divider + 2]).toBe('')
    return lines[divider + 1]!
  }
  /** The cells as GitHub reads them: `\\` pairs up first, then `\|` is a literal pipe. */
  const cells = (line: string) => line.match(/(?:\\.|[^|\\])+/g)!.map(cell => cell.trim()).filter(Boolean)

  it.each([
    ['a pipe', 'home|search', '`home\\|search`'],
    ['a pipe already escaped', 'a\\|b', '`a\\\\\\|b`'],
    ['line breaks', '{\n  "a": 1,\r\n  "b": 2\n}', '`{ "a": 1, "b": 2 }`'],
    ['a backtick', 'a`b', '`` a`b ``'],
  ])('keeps a value with %s in its own cell', (_case, value, expected) => {
    const line = tableRow(row('page', 'string', value))
    expect(line).toBe('| `page` | string |  | ' + expected + ' |  |')
    expect(cells(line)).toHaveLength(3)
  })

  it('keeps documented values with a pipe or a line break in theirs', () => {
    const line = tableRow({
      ...row('page', 'string', 'x'),
      contexts: [{ variable_name: 'v', values: ['a|b', 'c\nd'] }] as unknown as SpecRow['contexts'],
    })
    expect(line).toBe('| `page` | string |  | `x` | v: a\\|b, c d |')
  })
})
