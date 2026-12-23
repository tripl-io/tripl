import { StrictMode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { mergeList, type RebaseOptions } from '@/lib/draftRebase'
import { useServerDraft } from './useServerDraft'

interface Item {
  name: string
  note: string
  tags: string[]
}
const V1: Item = { name: 'one', note: 'n1', tags: ['a'] }
const V2: Item = { name: 'two', note: 'n2', tags: ['a', 'b'] }
const toDraft = (item: Item | null): Item =>
  item ? { name: item.name, note: item.note, tags: item.tags } : { name: '', note: '', tags: [] }

function setup(initial: Item | null, { options, convert = toDraft }: {
  options?: RebaseOptions<Item>
  convert?: typeof toDraft
} = {}) {
  return renderHook(({ source }) => useServerDraft(source, convert, options), {
    initialProps: { source: initial },
  })
}

describe('useServerDraft', () => {
  it('converts the source once per object, so minted ids stay put', () => {
    const convert = vi.fn(toDraft)
    const { result, rerender } = setup(V1, { convert })
    const first = result.current.draft
    act(() => result.current.patch({ name: 'mine' }))
    rerender({ source: V1 })
    expect(convert).toHaveBeenCalledTimes(1)
    expect(result.current.base).toBe(first)
    rerender({ source: V2 })
    expect(convert).toHaveBeenCalledTimes(2)
  })

  it('keeps an edit through a refetch that changed nothing', () => {
    const { result, rerender } = setup(V1)
    act(() => result.current.patch({ name: 'mine' }))
    rerender({ source: structuredClone(V1) })
    expect(result.current.draft).toEqual({ ...V1, name: 'mine' })
    expect(result.current.base).toEqual(V1)
  })

  it('adopts new server data into a clean draft, on the render that brings it', () => {
    const { result, rerender } = setup(V1)
    rerender({ source: V2 })
    expect(result.current.draft).toEqual(V2)
    expect(result.current.base).toEqual(V2)
  })

  it('never renders the old draft next to the new source', () => {
    const seen: string[] = []
    const { rerender } = renderHook(
      ({ source }) => {
        const { draft } = useServerDraft(source, toDraft)
        seen.push(`${source.name}:${draft.name}`)
      },
      { initialProps: { source: V1 } },
    )
    rerender({ source: V2 })
    expect(new Set(seen)).toEqual(new Set(['one:one', 'two:two']))
  })

  it('keeps the edited fields of a dirty draft and adopts the rest', () => {
    const { result, rerender } = setup(V1, { options: { merge: { tags: mergeList } } })
    act(() => result.current.patch({ name: 'mine', tags: ['a', 'x'] }))
    rerender({ source: V2 })
    expect(result.current.draft).toEqual({ name: 'mine', note: 'n2', tags: ['a', 'b', 'x'] })
    expect(result.current.base).toEqual(V2)
  })

  it('takes a value or an updater in setDraft, each seeing the one before', () => {
    const { result } = setup(V1)
    act(() => {
      result.current.setDraft((draft) => ({ ...draft, name: `${draft.name}!` }))
      result.current.setDraft((draft) => ({ ...draft, name: `${draft.name}!` }))
    })
    expect(result.current.draft.name).toBe('one!!')
    act(() => result.current.setDraft(V2))
    expect(result.current.draft).toEqual(V2)
    expect(result.current.base).toEqual(V1)
  })

  it('is clean after a save, before the refetch, and stays so when it lands', () => {
    const { result, rerender } = setup(V1)
    act(() => result.current.patch({ name: 'mine' }))
    act(() => result.current.settle(result.current.draft))
    // The prop is still the pre-save object.
    rerender({ source: V1 })
    expect(result.current.draft.name).toBe('mine')
    expect(result.current.base).toEqual(result.current.draft)

    rerender({ source: { ...V1, name: 'mine', note: 'theirs' } })
    expect(result.current.draft).toEqual({ ...V1, name: 'mine', note: 'theirs' })
    expect(result.current.base).toEqual(result.current.draft)
  })

  it('keeps what was typed while the save was in flight', () => {
    const { result } = setup(V1)
    act(() => result.current.patch({ name: 'sent' }))
    const sent = result.current.draft
    act(() => result.current.patch({ name: 'sent and more' }))
    act(() => result.current.settle(sent))
    expect(result.current.draft.name).toBe('sent and more')
    expect(result.current.base.name).toBe('sent')
  })

  it("adopts the server's own spelling of what was saved, except where the user typed on", () => {
    const { result } = setup(V1)
    act(() => result.current.patch({ name: ' mine ', note: ' note ' }))
    const sent = result.current.draft
    act(() => result.current.patch({ note: 'typed on' }))
    act(() => result.current.settle(sent, { ...sent, name: 'mine', note: 'note' }))
    expect(result.current.draft).toMatchObject({ name: 'mine', note: 'typed on' })
    expect(result.current.base).toMatchObject({ name: 'mine', note: 'note' })
  })

  it('resets to the current base, or to a given value that becomes the base', () => {
    const { result, rerender } = setup(V1)
    act(() => result.current.patch({ name: 'mine' }))
    rerender({ source: V2 })
    act(() => result.current.reset())
    expect(result.current.draft).toEqual(V2)

    const start = { ...V1, name: 'start' }
    act(() => result.current.reset(start))
    expect(result.current.draft).toEqual(start)
    expect(result.current.base).toEqual(start)
  })

  it('starts a create form from a null source', () => {
    const { result, rerender } = setup(null)
    expect(result.current.draft).toEqual({ name: '', note: '', tags: [] })
    act(() => result.current.patch({ name: 'new' }))
    rerender({ source: null })
    expect(result.current.draft.name).toBe('new')
  })

  it('keeps its functions stable, with inline options too', () => {
    const { result, rerender } = renderHook(
      ({ source }) => useServerDraft(source, toDraft, { units: [['name', 'note']] }),
      { initialProps: { source: V1 } },
    )
    const { setDraft, patch, reset, settle } = result.current
    rerender({ source: V2 })
    expect(result.current).toMatchObject({ setDraft, patch, reset, settle })
    expect(result.current.settle).toBe(settle)
    expect(result.current.patch).toBe(patch)
  })

  it('does the same under StrictMode', () => {
    const { result, rerender } = renderHook(({ source }) => useServerDraft(source, toDraft), {
      initialProps: { source: V1 },
      wrapper: StrictMode,
    })
    act(() => result.current.patch({ name: 'mine' }))
    rerender({ source: V2 })
    expect(result.current.draft).toEqual({ ...V2, name: 'mine' })
    act(() => result.current.settle(result.current.draft))
    expect(result.current.base.name).toBe('mine')
  })
})
