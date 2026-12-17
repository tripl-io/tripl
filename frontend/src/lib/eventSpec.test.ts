import { describe, expect, it } from 'vitest'
import type { FieldDefinition } from '@/types'
import { buildExamplePayload, countRequired, fieldRequirement, parseJsonValue, type SpecRow } from './eventSpec'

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
