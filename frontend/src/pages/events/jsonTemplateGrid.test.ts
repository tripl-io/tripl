import { describe, expect, it } from 'vitest'
import { formatJsonTemplate, jsonKeyProblem, validateJsonWithVars } from './jsonTemplate'
import {
  cellText,
  cellToRaw,
  parseTemplateRows,
  rowProblem,
  serializeTemplateRows,
  tokenOf,
} from './jsonTemplateGrid'

describe('parseTemplateRows', () => {
  it('reads a flat object of references and literals, keeping each value as written', () => {
    const rows = parseTemplateRows('{"currency":"${currency}","price":${price},"source":"cta","n":1}')
    expect(rows).toEqual([
      { key: 'currency', raw: '"${currency}"' },
      { key: 'price', raw: '${price}' },
      { key: 'source', raw: '"cta"' },
      { key: 'n', raw: '1' },
    ])
  })

  it('keeps tokens inside a nested value', () => {
    const [row] = parseTemplateRows('{"cart":{"id":"${cart_id}"}}')!
    expect(row!.raw).toBe('{\n  "id": "${cart_id}"\n}')
  })

  it('reads an empty value as no rows, and refuses what is not one object', () => {
    expect(parseTemplateRows('')).toEqual([])
    expect(parseTemplateRows('[1, 2]')).toBeNull()
    expect(parseTemplateRows('42')).toBeNull()
    expect(parseTemplateRows('{"a":')).toBeNull()
    // Two equal keys: the grid would silently drop one.
    expect(parseTemplateRows('{"a":1,"a":2}')).toBeNull()
    // Also beside a nested object, whose own keys are not the top level's.
    expect(parseTemplateRows('{"a":1,"cart":{"id":"x","n":2},"a":2}')).toBeNull()
    expect(parseTemplateRows('{"a":"x:\\"y","cart":[{"id":1}]}')).toHaveLength(2)
  })
})

describe('numbers and keys as written', () => {
  const NUMBERS = ['9007199254740993', '-12345678901234567890', '1e400', '1.0', '1.10', '0.1234567890123456789']

  it.each(NUMBERS)('carries %s through Format and the grid', number => {
    const text = `{"id":${number},"list":[${number}],"screen":"\${screen}"}`
    expect(formatJsonTemplate(text)).toBe(
      `{\n  "id": ${number},\n  "list": [\n    ${number}\n  ],\n  "screen": "\${screen}"\n}`,
    )
    const rows = parseTemplateRows(text)!
    expect(rows[0]).toEqual({ key: 'id', raw: number })
    expect(serializeTemplateRows(rows)).toBe(formatJsonTemplate(text))
  })

  it.each([
    '{}', '[]', '{"a":{},"b":[]}', '[[1,[]],{"a":[{"b":null}]}]', '"plain"', 'true',
    '{"s":"a, b: {c} [d] \\"e\\" \\\\"}', ' {"a" : 1 ,\n "b":2 } ',
  ])('lays out %s the way JSON.stringify does', text => {
    expect(formatJsonTemplate(text)).toBe(JSON.stringify(JSON.parse(text), null, 2))
  })

  it('keeps the order of keys that look like numbers', () => {
    expect(parseTemplateRows('{"b":1,"2":2,"1":3}')!.map(row => row.key)).toEqual(['b', '2', '1'])
  })

  it('refuses text that is not JSON', () => {
    for (const text of ['', '{"a":}', '{"a":1,}', "{'a':1}", '{a:1}', '{"a":01}']) {
      expect(formatJsonTemplate(text)).toBeNull()
    }
  })
})

describe('jsonKeyProblem', () => {
  it('names a repeated key at any depth, and an empty one at the top', () => {
    expect(jsonKeyProblem('{"a":1,"a":2}')).toMatchObject({ nested: false })
    expect(jsonKeyProblem('{"a":1,"\\u0061":2}')).toMatchObject({ nested: false })
    expect(jsonKeyProblem('{"a":[{"b":1,"b":"${x}"}]}')).toMatchObject({ nested: true })
    expect(jsonKeyProblem('{" ":1}')).toMatchObject({ nested: false })
  })

  it('reads a bare ${token} typed where a key belongs without failing', () => {
    expect(jsonKeyProblem('{${x}: 1}')).toBeNull()
    expect(parseTemplateRows('{${x}: 1}')).toBeNull()
  })

  it('accepts the same key in different objects, and leaves broken text to the validator', () => {
    for (const text of ['', '[]', '{"a":{"a":1},"b":{"a":1}}', '[{"a":1},{"a":2}]', '{"a":"a","b":"a"}', '{"a":1,"a":']) {
      expect(jsonKeyProblem(text)).toBeNull()
    }
  })
})

describe('serializeTemplateRows', () => {
  it('round-trips through the parser and stays a valid template', () => {
    const text = '{"currency":"${currency}","price":${price},"cart":{"id":"${cart_id}"},"ok":true}'
    const rows = parseTemplateRows(text)!
    const out = serializeTemplateRows(rows)
    expect(validateJsonWithVars(out)).toBeNull()
    expect(parseTemplateRows(out)).toEqual(rows)
    expect(out).toContain('"price": ${price}')
  })

  it('writes nothing for no rows, so an emptied grid clears the field', () => {
    expect(serializeTemplateRows([])).toBe('')
  })
})

describe('value cells', () => {
  it('shows a reference as ${name} and writes it quoted', () => {
    expect(cellText('"${currency}"')).toBe('${currency}')
    expect(cellText('${price}')).toBe('${price}')
    expect(cellToRaw('${currency}')).toBe('"${currency}"')
    expect(tokenOf('"${a.b}"')).toBe('a.b')
  })

  it('reads JSON as JSON and anything else as a string', () => {
    expect(cellToRaw('42')).toBe('42')
    expect(cellToRaw('true')).toBe('true')
    expect(cellToRaw('{"a":1}')).toBe('{"a":1}')
    expect(cellToRaw('checkout')).toBe('"checkout"')
    expect(cellToRaw('1.')).toBe('"1."')
    expect(cellToRaw('')).toBe('""')
  })

  it('quotes a string only where bare text would read back as something else', () => {
    expect(cellText('"checkout"')).toBe('checkout')
    expect(cellText('"42"')).toBe('"42"')
    expect(cellText('"true"')).toBe('"true"')
    for (const typed of ['checkout', '42', '"42"', 'with space ', '${x}', '-']) {
      expect(cellText(cellToRaw(typed))).toBe(typed)
    }
  })
})

describe('typing a value that starts like JSON', () => {
  it.each(['3 days', '3.5 kg', 'true story', 'false alarm', 'null and void', '${currency} total', '-1 day', '[1] first'])(
    'keeps the space in %s, one keystroke at a time',
    text => {
      let shown = ''
      for (const ch of text) shown = cellText(cellToRaw(shown + ch))
      expect(shown).toBe(text)
    },
  )

  it('leaves a trailing space out of what is saved', () => {
    expect(serializeTemplateRows([
      { key: 'n', raw: cellToRaw('3 ') },
      { key: 'v', raw: cellToRaw(' ${x} ') },
    ])).toBe('{\n  "n": 3,\n  "v": "${x}"\n}')
  })
})

describe('rowProblem', () => {
  it('names an empty or repeated key', () => {
    const rows = [{ key: 'a', raw: '1' }, { key: '', raw: '2' }, { key: 'a', raw: '3' }]
    expect(rowProblem(rows, 0)).toBeNull()
    expect(rowProblem(rows, 1)).toBe('Name the key.')
    expect(rowProblem(rows, 2)).toBe('a is already a key.')
  })
})
