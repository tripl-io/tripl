import type { AnomalySettingsDraft, ProjectAnomalySettings } from '@/types'

/**
 * The detection settings as they are edited on the Detection card: one draft
 * for every field, saved together. The numbers stay text while typed so an
 * empty field is not read as 0. "Preview impact" reads this same draft, so the
 * card has one set of inputs instead of a second copy beside the preview.
 */
export const NUMBER_FIELDS = [
  { key: 'sigma_threshold', label: 'Sigma threshold', min: 0.1, step: '0.1' },
  { key: 'min_expected_count', label: 'Min expected count', min: 0, step: '1' },
  { key: 'baseline_window_buckets', label: 'Baseline window (buckets)', min: 1, step: '1' },
  { key: 'min_history_buckets', label: 'Min history (buckets)', min: 1, step: '1' },
  { key: 'recent_signal_window_hours', label: 'Open signal window (hours)', min: 1, max: 720, step: '1' },
  { key: 'anomaly_ingestion_settling_minutes', label: 'Ingestion settling (minutes)', min: 0, max: 1440, step: '1' },
] as const

export const SCOPE_FIELDS = [
  { key: 'detect_project_total', label: 'Project total' },
  { key: 'detect_event_types', label: 'Event types' },
  { key: 'detect_events', label: 'Events' },
  { key: 'detect_metrics', label: 'Metrics' },
] as const

export type NumberKey = (typeof NUMBER_FIELDS)[number]['key']
export type ScopeKey = (typeof SCOPE_FIELDS)[number]['key']
export type DetectorDraft = Record<NumberKey, string> & Record<ScopeKey, boolean>
export type SavedDetector = Pick<ProjectAnomalySettings, NumberKey | ScopeKey>

/** The four knobs a preview can score; the other two are not detector inputs. */
const PREVIEW_NUMBER_KEYS: readonly NumberKey[] = [
  'sigma_threshold',
  'min_expected_count',
  'baseline_window_buckets',
  'min_history_buckets',
]

export function draftOf(settings: SavedDetector): DetectorDraft {
  const draft: Record<string, string | boolean> = {}
  for (const field of NUMBER_FIELDS) draft[field.key] = String(settings[field.key])
  for (const field of SCOPE_FIELDS) draft[field.key] = settings[field.key]
  return draft as DetectorDraft
}

/** The parsed number, or null when the text is empty or not a number. */
export function parseNumber(text: string): number | null {
  const trimmed = text.trim()
  if (trimmed === '') return null
  const value = Number(trimmed)
  return Number.isFinite(value) ? value : null
}

export function boundsOf(
  key: NumberKey,
  draft: DetectorDraft,
  saved: SavedDetector,
): { min: number; max: number | undefined } {
  const field = NUMBER_FIELDS.find(f => f.key === key)!
  const min: number = field.min
  const max: number | undefined = 'max' in field ? field.max : undefined
  // The settling allowance and the open signal window constrain each other (the
  // backend refuses the pair from both sides), so each bound follows the other
  // field as drafted, and saving both together is accepted.
  const windowHours = parseNumber(draft.recent_signal_window_hours) ?? saved.recent_signal_window_hours
  const settling =
    parseNumber(draft.anomaly_ingestion_settling_minutes) ?? saved.anomaly_ingestion_settling_minutes
  if (key === 'anomaly_ingestion_settling_minutes') {
    return { min, max: Math.max(0, Math.min(1440, windowHours * 60 - 1)) }
  }
  if (key === 'recent_signal_window_hours') {
    return { min: Math.max(1, Math.floor(settling / 60) + 1), max }
  }
  return { min, max }
}

/** Counts and windows are whole numbers; the backend answers a decimal with a 422. */
function isWholeNumberField(key: NumberKey): boolean {
  return NUMBER_FIELDS.find(f => f.key === key)?.step === '1'
}

/** What is wrong with one number as drafted, or null. */
export function fieldError(key: NumberKey, draft: DetectorDraft, saved: SavedDetector): string | null {
  const raw = draft[key].trim()
  const { min, max } = boundsOf(key, draft, saved)
  const value = parseNumber(raw)
  if (value === null) return 'Enter a number. Not saved.'
  if (isWholeNumberField(key) && !Number.isInteger(value)) return `${raw} is not a whole number. Not saved.`
  if (value < min || (max !== undefined && value > max)) {
    return max !== undefined
      ? `${raw} is out of range: use ${min} to ${max}. Not saved.`
      : `${raw} is below the minimum (${min}). Not saved.`
  }
  return null
}

/** The fields that differ from the saved settings, as a PATCH body. */
export function patchOf(draft: DetectorDraft, saved: SavedDetector): Partial<ProjectAnomalySettings> {
  const patch: Record<string, number | boolean> = {}
  for (const field of NUMBER_FIELDS) {
    const value = parseNumber(draft[field.key])
    if (value !== null && value !== saved[field.key]) patch[field.key] = value
  }
  for (const field of SCOPE_FIELDS) {
    if (draft[field.key] !== saved[field.key]) patch[field.key] = draft[field.key]
  }
  return patch as Partial<ProjectAnomalySettings>
}

export function hasErrors(draft: DetectorDraft, saved: SavedDetector): boolean {
  return NUMBER_FIELDS.some(field => fieldError(field.key, draft, saved) !== null)
}

/** The detector knobs that differ from saved; null while a previewed number is unusable. */
export function previewChangesOf(draft: DetectorDraft, saved: SavedDetector): AnomalySettingsDraft | null {
  const changes: Record<string, number | boolean> = {}
  for (const key of PREVIEW_NUMBER_KEYS) {
    const field = NUMBER_FIELDS.find(f => f.key === key)!
    const value = parseNumber(draft[key])
    if (value === null || value < field.min) return null
    if (field.step === '1' && !Number.isInteger(value)) return null
    if (value !== saved[key]) changes[key] = value
  }
  for (const field of SCOPE_FIELDS) {
    if (draft[field.key] !== saved[field.key]) changes[field.key] = draft[field.key]
  }
  return changes as AnomalySettingsDraft
}

type PreviewNumberKey =
  | 'sigma_threshold'
  | 'min_expected_count'
  | 'baseline_window_buckets'
  | 'min_history_buckets'
export type PreviewKnobs = Pick<SavedDetector, PreviewNumberKey | ScopeKey>

/** The previewable part of a draft, as a comparable string. */
export function previewKey(draft: DetectorDraft): string {
  return JSON.stringify([
    ...PREVIEW_NUMBER_KEYS.map(key => parseNumber(draft[key])),
    ...SCOPE_FIELDS.map(field => draft[field.key]),
  ])
}

/** The same string for knobs a finished run scored. */
export function previewKeyOf(knobs: PreviewKnobs): string {
  return JSON.stringify([
    ...PREVIEW_NUMBER_KEYS.map(key => knobs[key as PreviewNumberKey]),
    ...SCOPE_FIELDS.map(field => knobs[field.key]),
  ])
}
