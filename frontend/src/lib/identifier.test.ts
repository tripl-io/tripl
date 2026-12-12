import { describe, expect, it } from 'vitest'
import { NAME_MAX_LENGTH, toIdentifier, tooLong } from './identifier'

describe('toIdentifier', () => {
  it('derives snake_case, transliterating Cyrillic and stripping accents', () => {
    expect(toIdentifier('Checkout Conversion!', 'fb')).toBe('checkout_conversion')
    expect(toIdentifier('Конверсия оплаты', 'fb')).toBe('konversiya_oplaty')
    expect(toIdentifier('Café crème', 'fb')).toBe('cafe_creme')
  })

  it('falls back for a name with nothing to derive from, and stays empty for none', () => {
    expect(toIdentifier('转化率', 'metric_x')).toBe('metric_x')
    expect(toIdentifier('   ', 'metric_x')).toBe('')
  })

  it('derives a name within the backend limit from a display name that is not', () => {
    expect(NAME_MAX_LENGTH).toBe(255)
    // Transliteration lengthens Cyrillic: 100 characters of щ are 400 of shch.
    const name = toIdentifier('щ'.repeat(100), 'fb')
    expect(name.length).toBeLessThanOrEqual(NAME_MAX_LENGTH)
    expect(name.startsWith('shch')).toBe(true)
    // A cut that lands on a word gap leaves no trailing underscore.
    expect(toIdentifier(`${'a'.repeat(254)} b`, 'fb')).toBe('a'.repeat(254))
  })
})

describe('tooLong', () => {
  it('counts code points after the trim, as the backend does', () => {
    expect(tooLong('a'.repeat(3), 3)).toBe(false)
    expect(tooLong('a'.repeat(4), 3)).toBe(true)
    // An emoji is two UTF-16 units but one character to the backend.
    expect(tooLong('\u{1F600}'.repeat(3), 3)).toBe(false)
    expect(tooLong(` ${'a'.repeat(3)} `, 3)).toBe(false)
  })
})
