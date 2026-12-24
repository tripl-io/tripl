import type { EventType, FieldDefinition, Sensitivity } from '@/types'
import { countOf } from '@/lib/plural'
import { parseContract, type ContractDraft } from '../fieldContract'

export const FIELD_TYPES = ['string', 'number', 'boolean', 'json', 'enum', 'url']

// Which contract inputs a field type can use: bounds only mean
// something for numbers, a pattern only for text. An input with a saved value
// stays on screen whatever the type, so no rule is ever kept out of sight.
export const RANGE_FIELD_TYPES = new Set(['number'])
export const PATTERN_FIELD_TYPES = new Set(['string', 'url'])

// The row actions' look on the shared IconButton: small and quiet,
// darkening on hover AND keyboard focus — the old local button swapped its
// colour in JS `onMouseEnter`, so focus got nothing.
export const ROW_ICON_CLASS =
  'size-6 text-[var(--fg-subtle)] hover:bg-transparent hover:text-[var(--fg)] focus-visible:text-[var(--fg)]'
export const ROW_ICON_DANGER_CLASS =
  'size-6 text-[var(--fg-subtle)] hover:bg-transparent hover:text-[var(--danger)] focus-visible:text-[var(--danger)]'

/**
 * The field's contract rules in words, one per rule: the Contract cell shows
 * their count and lists them on hover, where a bare "1" said nothing.
 */
export function fieldContractRules(field: FieldDefinition): string[] {
  const rules: string[] = []
  if (field.is_required) rules.push('Required')
  const enumCount = field.field_type === 'enum' ? (field.enum_options?.length ?? 0) : 0
  if (enumCount > 0) rules.push(`One of ${countOf(enumCount, 'option', 'options')}`)
  if (field.contract_regex) rules.push(`Regex ${field.contract_regex}`)
  if (field.contract_min_value != null || field.contract_max_value != null) {
    rules.push(
      [
        field.contract_min_value != null ? `Min ${field.contract_min_value}` : null,
        field.contract_max_value != null ? `Max ${field.contract_max_value}` : null,
      ].filter(Boolean).join(' · '),
    )
  }
  return rules
}

/** "screen_view" -> "Screen View": the display name a type gets by default. */
export function displayNameFrom(name: string): string {
  return name
    .trim()
    .split(/[_\s]+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

export function sensitiveFieldCount(eventType: EventType): number {
  return eventType.field_definitions.filter((f) => f.sensitivity !== 'none').length
}

export interface FieldDraft extends ContractDraft {
  name: string
  display_name: string
  field_type: string
  is_required: boolean
  description: string
  enum_options: string[]
  sensitivity: Sensitivity
}

export function emptyDraft(): FieldDraft {
  return {
    name: '',
    display_name: '',
    field_type: 'string',
    is_required: false,
    description: '',
    enum_options: [],
    sensitivity: 'none',
    contract_max_bad_rate: '0',
    contract_required_max_null_rate: '',
    contract_regex: '',
    contract_min_value: '',
    contract_max_value: '',
  }
}

export function draftFromField(f: FieldDefinition): FieldDraft {
  return {
    name: f.name,
    display_name: f.display_name,
    field_type: f.field_type,
    is_required: f.is_required,
    description: f.description,
    enum_options: f.enum_options ?? [],
    sensitivity: f.sensitivity,
    contract_max_bad_rate: String(f.contract_max_bad_rate ?? 0),
    contract_required_max_null_rate:
      f.contract_required_max_null_rate == null ? '' : String(f.contract_required_max_null_rate),
    contract_regex: f.contract_regex ?? '',
    contract_min_value: f.contract_min_value == null ? '' : String(f.contract_min_value),
    contract_max_value: f.contract_max_value == null ? '' : String(f.contract_max_value),
  }
}

// Only ever called on a draft FieldEditPage has validated (validateContract):
// an input that does not parse is an error on the form, never a dropped or
// tightened rule.
export function draftContract(draft: FieldDraft) {
  return parseContract(draft)
}
