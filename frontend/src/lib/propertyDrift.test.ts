import { describe, expect, it } from 'vitest'
import type { PropertyDrift } from '@/api/propertyDrifts'
import {
  acceptLabel,
  describeNestedChange,
  describeNestedChanges,
  describePropertyDrift,
  intermittentSuffix,
  isActivePropertyDrift,
  joinWords,
  sortPropertyDrifts,
  typeChangeSentence,
} from './propertyDrift'

function drift(overrides: Partial<PropertyDrift>): PropertyDrift {
  return {
    id: 'd',
    variable_id: 'v',
    variable_name: 'plan',
    event_id: 'e',
    event_name: 'signup',
    scan_config_id: null,
    kind: 'new_property',
    detail: {},
    status: 'open',
    resolution_note: null,
    snoozed_until: null,
    resolved_at: null,
    resolved_by: null,
    detected_at: '2026-10-01T09:00:00Z',
    ...overrides,
  }
}

describe('property drift words (F23)', () => {
  it('says a required property absent from every row as such', () => {
    expect(describePropertyDrift(drift({ kind: 'missing_required', detail: { presence_rate: 0, threshold: 0.95 } })))
      .toBe('Required, but absent from every row the scan read.')
  })

  it('names what Accept does for each kind', () => {
    expect(acceptLabel(drift({ kind: 'new_property' }))).toBe('Add to list')
    expect(acceptLabel(drift({ kind: 'missing_required' }))).toBe('Make optional')
    expect(acceptLabel(drift({ kind: 'type_change', detail: { observed_type: 'datetime' } }))).toBe('Retype to datetime')
  })

  it('sorts the serious kinds first, then by property', () => {
    const sorted = sortPropertyDrifts([
      drift({ id: '1', kind: 'new_property', variable_name: 'a' }),
      drift({ id: '2', kind: 'type_change', variable_name: 'b' }),
      drift({ id: '3', kind: 'missing_required', variable_name: 'z' }),
      drift({ id: '4', kind: 'missing_required', variable_name: 'c' }),
    ])
    expect(sorted.map((row) => row.id)).toEqual(['4', '3', '2', '1'])
  })

  it('counts a lapsed snooze as active, like the backend', () => {
    const now = Date.parse('2026-10-02T00:00:00Z')
    expect(isActivePropertyDrift(drift({ status: 'open' }), now)).toBe(true)
    expect(isActivePropertyDrift(drift({ status: 'snoozed', snoozed_until: '2026-10-01T00:00:00Z' }), now)).toBe(true)
    expect(isActivePropertyDrift(drift({ status: 'snoozed', snoozed_until: '2026-10-03T00:00:00Z' }), now)).toBe(false)
    expect(isActivePropertyDrift(drift({ status: 'accepted' }), now)).toBe(false)
    expect(isActivePropertyDrift(drift({ status: 'false_positive' }), now)).toBe(false)
  })
})

describe('property drift words, every kind (F23)', () => {
  it('orders the most serious kind first, then by property and event', () => {
    const sorted = sortPropertyDrifts([
      drift({ id: '1', kind: 'new_property', variable_name: 'a' }),
      drift({ id: '2', kind: 'type_change', variable_name: 'b' }),
      drift({ id: '3', kind: 'missing_required', variable_name: 'c', event_name: null }),
      drift({ id: '4', kind: 'missing_required', variable_name: 'c', event_name: 'a' }),
      drift({ id: '5', kind: 'missing_required', variable_name: 'b' }),
    ])
    expect(sorted.map(d => d.id)).toEqual(['5', '3', '4', '2', '1'])
  })

  it('describes each kind, with rates as percentages', () => {
    expect(describePropertyDrift(drift({ kind: 'missing_required', detail: { presence_rate: 0.5, threshold: 0.955 } })))
      .toBe('Required, but carried on 50% of rows (threshold 95.5%).')
    expect(describePropertyDrift(drift({ kind: 'type_change', detail: { expected_type: 'number', observed_type: 'string' } })))
      .toBe('Typed number, but the scan saw string values.')
    expect(describePropertyDrift(drift({ kind: 'type_change', detail: {} })))
      .toBe('Typed ?, but the scan saw ? values.')
    expect(describePropertyDrift(drift({ kind: 'new_property', detail: {} })))
      .toBe("Carried on 0% of rows, but not on the event's property list.")
  })

  it('says Retype with no observed type', () => {
    expect(acceptLabel(drift({ kind: 'type_change', detail: {} }))).toBe('Retype')
  })

  it('counts open and lapsed snoozes as active, and nothing else', () => {
    const now = Date.parse('2026-10-02T00:00:00Z')
    expect(isActivePropertyDrift(drift({ status: 'open' }), now)).toBe(true)
    expect(isActivePropertyDrift(drift({ status: 'snoozed', snoozed_until: null }), now)).toBe(true)
    expect(isActivePropertyDrift(drift({ status: 'snoozed', snoozed_until: '2026-10-01T00:00:00Z' }), now)).toBe(true)
    expect(isActivePropertyDrift(drift({ status: 'snoozed', snoozed_until: '2026-10-03T00:00:00Z' }), now)).toBe(false)
    expect(isActivePropertyDrift(drift({ status: 'false_positive' }), now)).toBe(false)
  })
})

describe('nested and intermittent type changes', () => {
  const nested = [
    { path: 'seats', change: 'new_key' },
    { path: 'plan_id', change: 'missing_required' },
    { path: 'price', change: 'type_change', expected_type: 'number', observed_type: 'string' },
  ] as const

  it('names the changed keys, never json to json', () => {
    const row = drift({
      kind: 'type_change',
      detail: { expected_type: 'json', observed_type: 'json', nested_changes: [...nested] },
    })
    expect(typeChangeSentence(row)).toBe(
      'Property plan: keys changed: seats new, plan_id missing though required, price number→string',
    )
    expect(describePropertyDrift(row)).not.toContain('json')
  })

  it('names three keys and counts the rest', () => {
    const extra = [{ path: 'a', change: 'new_key' }, { path: 'b', change: 'new_key' }] as const
    const row = drift({ kind: 'type_change', detail: { observed_type: 'json', nested_changes: [...nested, ...extra] } })
    expect(describeNestedChanges(row)).toBe(
      'keys changed: seats new, plan_id missing though required, price number→string (+2 more)',
    )
  })

  it('says how many scans saw an intermittent drift, and only then', () => {
    const detail = { expected_type: 'number', observed_type: 'string' }
    const some = drift({ kind: 'type_change', detail: { ...detail, scans_checked: 7, scans_disagreed: 3 } })
    expect(describePropertyDrift(some)).toBe('Typed number, but the scan saw string values in 3 of 7 scans.')
    expect(typeChangeSentence(some)).toBe('Property plan changed type from number to string in 3 of 7 scans')
    const every = drift({ kind: 'type_change', detail: { ...detail, scans_checked: 7, scans_disagreed: 7 } })
    expect(typeChangeSentence(every)).toBe('Property plan changed type from number to string')
    const old = drift({ kind: 'type_change', detail })
    expect(intermittentSuffix(old)).toBe('')
  })

  it('labels Accept "Update schema" only for json with nested changes', () => {
    expect(acceptLabel(drift({ kind: 'type_change', detail: { observed_type: 'json', nested_changes: [...nested] } })))
      .toBe('Update schema')
    expect(acceptLabel(drift({ kind: 'type_change', detail: { observed_type: 'json', nested_changes: [] } })))
      .toBe('Retype to json')
  })

  it('describes a row with leftover nested changes but another observed type as a retype', () => {
    const row = drift({
      kind: 'type_change',
      detail: { expected_type: 'json', observed_type: 'array', nested_changes: [...nested] },
    })
    expect(acceptLabel(row)).toBe('Retype to array')
    expect(describePropertyDrift(row)).toBe('Typed json, but the scan saw array values.')
    expect(typeChangeSentence(row)).toBe('Property plan changed type from json to array')
  })

  it('joins a list in words', () => {
    expect(joinWords(['string'])).toBe('string')
    expect(joinWords(['string', 'boolean'])).toBe('string and boolean')
    expect(joinWords(['string', 'boolean', 'date'])).toBe('string, boolean and date')
  })

  it('names every observed type when scans saw more than one', () => {
    const detail = { expected_type: 'number', observed_type: 'boolean', observed_types: ['string', 'boolean'] }
    const some = drift({ kind: 'type_change', detail: { ...detail, scans_checked: 7, scans_disagreed: 3 } })
    expect(describePropertyDrift(some)).toBe('Typed number, but scans saw string and boolean values in 3 of 7 scans.')
    expect(typeChangeSentence(some)).toBe('Property plan changed type from number to string and boolean in 3 of 7 scans')
    expect(describePropertyDrift(drift({ kind: 'type_change', detail })))
      .toBe('Typed number, but scans saw string and boolean values.')
    const one = drift({ kind: 'type_change', detail: { ...detail, observed_types: ['boolean'] } })
    expect(describePropertyDrift(one)).toBe('Typed number, but the scan saw boolean values.')
  })

  it('never names the declared type among the observed ones', () => {
    const kept = drift({
      kind: 'type_change',
      detail: { expected_type: 'json', observed_type: 'string_array', observed_types: ['json', 'string_array'] },
    })
    expect(describePropertyDrift(kept)).toBe('Typed json, but scans saw string_array values.')
    expect(typeChangeSentence(kept)).toBe('Property plan changed type from json to string_array')
    const mixed = drift({
      kind: 'type_change',
      detail: { expected_type: 'json', observed_type: 'string', observed_types: ['json', 'string'], scans_checked: 1 },
    })
    expect(describePropertyDrift(mixed)).toBe('Typed json, but the scan saw string values.')
    const array = drift({
      kind: 'type_change',
      detail: { expected_type: 'json', observed_type: 'json', observed_schema: { type: 'array' } },
    })
    expect(describePropertyDrift(array)).toBe('Typed json, but the scan saw array values.')
    expect(typeChangeSentence(array)).toBe('Property plan changed type from json to array')
  })

  it('words an empty path and a type change without types like the alert', () => {
    expect(describeNestedChange({ path: '', change: 'new_key' })).toBe('(value) new')
    expect(describeNestedChange({ path: '', change: 'type_change', expected_type: 'number', observed_type: 'string' }))
      .toBe('(value) number→string')
    expect(describeNestedChange({ path: 'price', change: 'type_change', observed_type: 'string' }))
      .toBe('price changed type')
    expect(describeNestedChange({ path: '', change: 'type_change' })).toBe('(value) changed type')
  })
})
