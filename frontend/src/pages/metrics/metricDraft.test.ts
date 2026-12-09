import { describe, expect, it } from 'vitest'
import {
  METRIC_NAME_MAX_LENGTH,
  METRIC_UNIT_MAX_LENGTH,
  draftFromMetric,
  metricNameFromDisplayName,
  operandErrors,
  validateDraft,
  type FactOperandState,
} from './metricDraft'

const EMPTY_OPERAND: FactOperandState = {
  factTableId: '',
  aggregation: 'count',
  measureColumn: '',
  distinctColumn: '',
  filters: [],
}

describe('operandErrors', () => {
  it('names the aggregation the way the select shows it, not by its wire code', () => {
    const errors = operandErrors(
      { ...EMPTY_OPERAND, factTableId: 'ft-1', aggregation: 'avg' },
      'metric-fact',
      '',
    )
    expect(errors['metric-fact-measure']).toBe('A measure column is required for Average.')
  })

  it('says "Count distinct" for a missing distinct column, with the ratio side', () => {
    const errors = operandErrors(
      { ...EMPTY_OPERAND, factTableId: 'ft-1', aggregation: 'count_distinct' },
      'metric-num',
      'numerator',
    )
    expect(errors['metric-num-distinct']).toBe(
      'A numerator distinct column is required for Count distinct.',
    )
  })
})

describe('metric name and unit length', () => {
  // The backend caps name and display_name at 255 and unit at 50
  // (schemas/metric_definition.py); past them the save came back a bare 422.
  const draft = (over: { displayName?: string; name?: string; unit?: string }) => ({
    ...draftFromMetric(null),
    numeratorEventId: 'ev-1',
    displayName: 'Checkout',
    name: 'checkout',
    ...over,
  })

  it('accepts values at the backend limits', () => {
    expect(METRIC_NAME_MAX_LENGTH).toBe(255)
    expect(METRIC_UNIT_MAX_LENGTH).toBe(50)
    const errors = validateDraft(
      draft({ displayName: 'd'.repeat(255), name: 'n'.repeat(255), unit: 'u'.repeat(50) }),
      true,
    )
    expect(errors).toEqual({})
  })

  it('names each field that is over its limit', () => {
    const errors = validateDraft(
      draft({ displayName: 'd'.repeat(256), name: 'n'.repeat(256), unit: 'u'.repeat(51) }),
      true,
    )
    expect(errors['metric-display-name']).toBe('Display name must be at most 255 characters.')
    expect(errors['metric-name']).toBe('Internal name must be at most 255 characters.')
    expect(errors['metric-unit']).toBe('Unit must be at most 50 characters.')
  })

  it('counts characters the way the backend does, after the trim the payload applies', () => {
    // An emoji is two UTF-16 units but one character to the backend.
    expect(validateDraft(draft({ unit: '\u{1F600}'.repeat(50) }), true)).toEqual({})
    expect(validateDraft(draft({ unit: ` ${'u'.repeat(50)} ` }), true)).toEqual({})
  })

  it('derives an internal name within the limit from a display name that is not', () => {
    // Transliteration lengthens Cyrillic: 100 characters of щ are 400 of shch.
    const name = metricNameFromDisplayName('щ'.repeat(100), 'metric_x')
    expect(name.length).toBeLessThanOrEqual(METRIC_NAME_MAX_LENGTH)
    expect(name.startsWith('shch')).toBe(true)
    // A cut that lands on a word gap leaves no trailing underscore.
    const gapped = metricNameFromDisplayName(`${'a'.repeat(254)} b`, 'metric_x')
    expect(gapped).toBe('a'.repeat(254))
  })
})
