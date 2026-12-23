import { describe, expect, it } from 'vitest'
import { changedFields, mergeList, mergeRecord, rebaseDraft, sameValue } from './draftRebase'

describe('sameValue', () => {
  it.each([
    ['key order', { a: 1, b: { c: 2, d: 3 } }, { b: { d: 3, c: 2 }, a: 1 }],
    ['nested arrays', [{ id: 1 }, [2]], [{ id: 1 }, [2]]],
    ['NaN', Number.NaN, Number.NaN],
    ['null-prototype objects', Object.assign(Object.create(null), { a: 1 }), { a: 1 }],
    ['a missing key and an undefined one', { a: 1 }, { a: 1, b: undefined }],
    ['dates', new Date(5), new Date(5)],
  ])('ignores %s', (_, a, b) => {
    expect(sameValue(a, b)).toBe(true)
    expect(sameValue(b, a)).toBe(true)
  })

  it('tells every kind of empty apart', () => {
    const empties = [null, undefined, '', [], {}, 0, false]
    empties.forEach((a, i) => {
      empties.forEach((b, j) => expect(sameValue(a, b)).toBe(i === j))
    })
  })

  it.each([
    ['array order', [1, 2], [2, 1]],
    ['array length', [1], [1, 2]],
    ['a string and its number', '30', 30],
    ['an extra key', { a: 1 }, { a: 1, b: null }],
    ['a nested value', { a: { b: 1 } }, { a: { b: 2 } }],
    ['dates', new Date(5), new Date(6)],
  ])('sees %s', (_, a, b) => {
    expect(sameValue(a, b)).toBe(false)
    expect(sameValue(b, a)).toBe(false)
  })
})

describe('rebaseDraft', () => {
  it.each([
    ['untouched: takes the new server value', 'old', 'old', 'new', 'new'],
    ['touched: stays', 'mine', 'old', 'old', 'mine'],
    ['both changed the same way', 'new', 'old', 'new', 'new'],
    ['both changed differently: the edit stays', 'mine', 'old', 'new', 'mine'],
    ['edited to empty', '', 'old', 'new', ''],
    ['edited to null', null, 'old', 'new', null],
  ])('%s', (_, draft, base, next, expected) => {
    expect(rebaseDraft<{ f: string | null }>({ f: draft }, { f: base }, { f: next })).toEqual({ f: expected })
  })

  it('follows the server again once the user has put the old value back', () => {
    const edited = rebaseDraft({ f: 'mine' }, { f: 'old' }, { f: 'v2' })
    expect(edited).toEqual({ f: 'mine' })
    expect(rebaseDraft({ f: 'v2' }, { f: 'v2' }, { f: 'v3' })).toEqual({ f: 'v3' })
  })

  it('decides each field on its own, and changes none of its inputs', () => {
    const draft: Readonly<{ name: string; note: string }> = Object.freeze({ name: 'mine', note: 'old' })
    const base = Object.freeze({ name: 'old', note: 'old' })
    const next = Object.freeze({ name: 'new', note: 'new' })
    expect(rebaseDraft(draft, base, next)).toEqual({ name: 'mine', note: 'new' })
  })

  it.each([
    ['one member touched: the whole unit stays', 'json', { type: 'json', schema: 'a', note: 'new' }],
    ['no member touched: the whole unit follows', 'text', { type: 'enum', schema: 'b', note: 'new' }],
  ])('unit, %s', (_, draftType, expected) => {
    const base = { type: 'text', schema: 'a', note: 'old' }
    expect(
      rebaseDraft({ ...base, type: draftType }, base, { type: 'enum', schema: 'b', note: 'new' }, {
        units: [['type', 'schema']],
      }),
    ).toEqual(expected)
  })

  it('lets a merger combine both sides of its field', () => {
    expect(
      rebaseDraft({ tags: ['a', 'mine'] }, { tags: ['a'] }, { tags: ['a', 'theirs'] }, { merge: { tags: mergeList } }),
    ).toEqual({ tags: ['a', 'theirs', 'mine'] })
  })
})

describe('changedFields', () => {
  it('is empty when nothing changed, whatever the references', () => {
    expect(changedFields({ a: [1], b: { c: 1, d: 2 } }, { a: [1], b: { d: 2, c: 1 } })).toEqual({})
  })

  it('carries only the changed fields, cleared ones included', () => {
    expect(
      changedFields<Record<string, unknown>>(
        { same: 1, text: '', nothing: null, list: [] },
        { same: 1, text: 'x', nothing: 'x', list: ['x'] },
      ),
    ).toEqual({ text: '', nothing: null, list: [] })
  })

  it('sends a whole unit when one member changed, and none of it otherwise', () => {
    const base = { type: 'text', schema: 'a', note: 'n' }
    const units = [['type', 'schema']] as const
    expect(changedFields({ ...base, type: 'json' }, base, units)).toEqual({ type: 'json', schema: 'a' })
    expect(changedFields({ ...base, note: 'm' }, base, units)).toEqual({ note: 'm' })
  })
})

describe('mergeList', () => {
  it.each([
    ['user adds', ['a', 'b'], ['a'], ['a'], ['a', 'b']],
    ['user removes', [], ['a'], ['a'], []],
    ['server adds', ['a'], ['a'], ['a', 'b'], ['a', 'b']],
    ['server removes', ['a', 'b'], ['a', 'b'], ['a'], ['a']],
    ['both add', ['a', 'mine'], ['a'], ['a', 'theirs'], ['a', 'theirs', 'mine']],
    ['both add the same item', ['a', 'b'], ['a'], ['a', 'b'], ['a', 'b']],
    ['both remove', ['b', 'c'], ['a', 'b', 'c'], ['a', 'c'], ['c']],
    ['user removes, server adds', [], ['a'], ['a', 'b'], ['b']],
    ['user adds, server removes', ['a', 'b'], ['a'], [], ['b']],
    ['each side does both', ['a', 'mine'], ['a', 'b', 'c'], ['b', 'c', 'theirs'], ['theirs', 'mine']],
    ['duplicates', ['a', 'b', 'b'], ['a'], ['a', 'c', 'c'], ['a', 'c', 'b']],
  ])('%s', (_, draft, base, next, expected) => {
    expect(mergeList(draft, base, next)).toEqual(expected)
  })

  it('keeps the order the user chose while the server list is the same', () => {
    expect(mergeList(['b', 'a'], ['a', 'b'], ['a', 'b'])).toEqual(['b', 'a'])
  })
})

describe('mergeRecord', () => {
  type Values = Record<string, string>
  it.each<[string, Values, Values, Values, Values]>([
    ['user adds', { a: '1', b: '2' }, { a: '1' }, { a: '1' }, { a: '1', b: '2' }],
    ['user edits', { a: 'mine' }, { a: '1' }, { a: '1' }, { a: 'mine' }],
    ['user deletes', {}, { a: '1' }, { a: '1' }, {}],
    ['server adds', { a: '1' }, { a: '1' }, { a: '1', b: '2' }, { a: '1', b: '2' }],
    ['server edits', { a: '1' }, { a: '1' }, { a: '2' }, { a: '2' }],
    ['server deletes', { a: '1' }, { a: '1' }, {}, {}],
    ['both edit one key', { a: 'mine' }, { a: '1' }, { a: 'theirs' }, { a: 'mine' }],
    ['user edits, server deletes', { a: 'mine' }, { a: '1' }, {}, { a: 'mine' }],
    ['user deletes, server edits', {}, { a: '1' }, { a: '2' }, {}],
    ['different keys', { a: 'mine', b: '1' }, { a: '1', b: '1' }, { a: '1', b: 'theirs' }, { a: 'mine', b: 'theirs' }],
  ])('%s', (_, draft, base, next, expected) => {
    expect(mergeRecord(draft, base, next)).toEqual(expected)
  })
})
