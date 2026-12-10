// Cyrillic → Latin, so a Russian display name still yields a readable
// identifier; every other script falls through to the generic fallback.
const CYRILLIC: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i',
  й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't',
  у: 'u', ф: 'f', х: 'kh', ц: 'ts', ч: 'ch', ш: 'sh', щ: 'shch', ъ: '', ы: 'y',
  ь: '', э: 'e', ю: 'yu', я: 'ya', і: 'i', ї: 'yi', є: 'ye', ґ: 'g',
}

/**
 * The backend's cap on a metric's or fact table's `name` and `display_name`
 * (`_MetricDefinitionBase` in schemas/metric_definition.py, `FactTableCreate` in
 * schemas/fact_table.py).
 */
export const NAME_MAX_LENGTH = 255

/**
 * Over `max` characters as the backend counts them: code points, not UTF-16
 * units, and after the trim both forms' payloads apply.
 */
export function tooLong(value: string, max: number): boolean {
  return Array.from(value.trim()).length > max
}

/**
 * Derive a snake_case identifier from a display name: transliterated and
 * stripped of accents, lower-cased, runs of anything else collapsed to one
 * underscore, trimmed. A name with nothing Latin left in it (Chinese, Arabic…)
 * yields `fallback` instead of the empty string it used to, which left the
 * required internal-name field blank until submit. Shared by the
 * metric and fact-table forms, which both pre-fill an internal name this way.
 *
 * Cut to `NAME_MAX_LENGTH`: transliteration lengthens Cyrillic (`щ` is
 * `shch`), so a display name well within its limit could derive a name four
 * times over it, in a field both forms keep folded away.
 */
export function toIdentifier(input: string, fallback: string): string {
  const latin = input
    .toLowerCase()
    .replace(/[Ѐ-ӿ]/g, char => CYRILLIC[char] ?? '')
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
  const snake = latin
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+/, '')
    .slice(0, NAME_MAX_LENGTH)
    .replace(/_+$/, '')
  if (snake) return snake
  return input.trim() ? fallback : ''
}
