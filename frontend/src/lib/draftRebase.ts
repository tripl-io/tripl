/**
 * Three-way merge between a form's draft, the server value it started from
 * (`base`) and a newer server value (`next`), plus the matching diff for a
 * PATCH that carries only what the user changed.
 */

export type DraftMergers<T> = {
  readonly [K in keyof T]?: (draft: T[K], base: T[K], next: T[K]) => T[K]
}

export interface RebaseOptions<T> {
  /** Per-field merges for lists and maps, where keeping one whole side would lose the other's edits. */
  merge?: DraftMergers<T>
  /** Fields that only make sense together: touching one keeps, or sends, all of them. */
  units?: readonly (readonly (keyof T)[])[]
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null) return false
  const prototype: unknown = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}

/**
 * Structural equality. Object key order is ignored, array order matters. A key
 * holding `undefined` equals a missing one, because JSON cannot tell them apart
 * and a diff that did would never be empty.
 */
export function sameValue(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, index) => sameValue(item, b[index]))
  }
  if (a instanceof Date && b instanceof Date) return a.getTime() === b.getTime()
  if (isPlainObject(a) && isPlainObject(b)) {
    return [...new Set([...Object.keys(a), ...Object.keys(b)])].every((key) => sameValue(a[key], b[key]))
  }
  return false
}

function keysOf<T extends object>(...values: T[]): (keyof T)[] {
  return [...new Set(values.flatMap((value) => Object.keys(value)))] as (keyof T)[]
}

/** The fields where `value` differs from `base`, widened to whole units. */
function touchedKeys<T extends object>(
  value: T,
  base: T,
  units: RebaseOptions<T>['units'] = [],
): Set<keyof T> {
  const edited = new Set(keysOf(value, base).filter((key) => !sameValue(value[key], base[key])))
  const touched = new Set(edited)
  for (const unit of units) {
    if (unit.some((key) => edited.has(key))) unit.forEach((key) => touched.add(key))
  }
  return touched
}

/** Move a draft onto newer server data: edited fields stay, untouched ones take `next`. */
export function rebaseDraft<T extends object>(
  draft: T,
  base: T,
  next: T,
  { merge = {}, units }: RebaseOptions<T> = {},
): T {
  const touched = touchedKeys(draft, base, units)
  const result = { ...next }
  for (const key of keysOf(draft, base, next)) {
    const merger = merge[key]
    if (merger) result[key] = merger(draft[key], base[key], next[key])
    else if (touched.has(key)) result[key] = draft[key]
  }
  return result
}

/** The part of `value` that differs from `base`: the body of a PATCH. */
export function changedFields<T extends object>(
  value: T,
  base: T,
  units?: RebaseOptions<T>['units'],
): Partial<T> {
  const touched = touchedKeys(value, base, units)
  const patch: Partial<T> = {}
  for (const key of keysOf(value)) {
    if (touched.has(key)) patch[key] = value[key]
  }
  return patch
}

/** `next` without what the user removed, plus what the user added. */
export function mergeList(draft: string[], base: string[], next: string[]): string[] {
  // Membership says nothing about order, so an order the user chose survives
  // only while the server's list has not moved.
  if (sameValue(base, next)) return draft
  const before = new Set(base)
  const kept = new Set(draft)
  return [
    ...new Set([
      ...next.filter((item) => kept.has(item) || !before.has(item)),
      ...draft.filter((item) => !before.has(item)),
    ]),
  ]
}

/** {@link mergeList} for a map: the user's added, edited and deleted keys win, the rest come from `next`. */
export function mergeRecord<V>(
  draft: Record<string, V>,
  base: Record<string, V>,
  next: Record<string, V>,
): Record<string, V> {
  const edited = new Set(
    keysOf(draft, base).filter(
      (key) => Object.hasOwn(draft, key) !== Object.hasOwn(base, key) || !sameValue(draft[key], base[key]),
    ),
  )
  return Object.fromEntries([
    ...Object.entries(next).filter(([key]) => !edited.has(key)),
    ...Object.entries(draft).filter(([key]) => edited.has(key)),
  ])
}
