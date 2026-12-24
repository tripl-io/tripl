import { Button } from '@/components/ui/button'
import { FilterBar, FilterSelect } from '@/components/ui/filter-bar'
import {
  MAGNITUDE_PRESETS,
  magnitudePresetLabel,
  type MagnitudeLevel,
} from '@/lib/signalMagnitude'
import { VERDICT_OPTIONS } from '@/lib/signalVerdict'
import {
  ALL_SCANS,
  toMagnitudeLevel,
  toVerdictFilter,
  type VerdictFilter,
} from './anomaliesHelpers'

export function AnomaliesFilterBar({
  hiddenInView,
  showHidden,
  showHiddenLabel,
  onToggleShowHidden,
  verdictFilter,
  onVerdictFilterChange,
  scanOptions,
  activeScanId,
  onScanIdChange,
  level,
  onLevelChange,
}: {
  hiddenInView: number
  showHidden: boolean
  showHiddenLabel: string
  onToggleShowHidden: () => void
  verdictFilter: VerdictFilter
  onVerdictFilterChange: (next: VerdictFilter) => void
  scanOptions: Array<{ id: string; label: string }>
  activeScanId: string
  onScanIdChange: (next: string) => void
  level: MagnitudeLevel
  onLevelChange: (next: MagnitudeLevel) => void
}) {
  return (
    // Filter chips, the one filter idiom: each shows its
    // current value ("Show changes: Significant") and applies instantly.
    // A segmented control is for switching views, not for filtering.
    <FilterBar className="min-w-0 max-w-full">
      {/* Muted / expected signals, back in the list on demand. */}
      {(hiddenInView > 0 || showHidden) && (
        <Button
          type="button"
          variant={showHidden ? 'secondary' : 'ghost'}
          size="sm"
          aria-pressed={showHidden}
          onClick={onToggleShowHidden}
        >
          {showHiddenLabel}
        </Button>
      )}
      {/* What still needs somebody's call, by default (#254). */}
      <FilterSelect
        label="Verdict"
        value={verdictFilter}
        onValueChange={(next) => onVerdictFilterChange(toVerdictFilter(next))}
        anyValue="all"
        anyLabel="All"
        options={[
          { value: 'needs', label: 'Needs verdict' },
          ...VERDICT_OPTIONS.map((option) => ({ value: option.verdict, label: option.label })),
        ]}
      />
      {/* Only worth the header room once there is something to choose
          between: a single-scan project gains nothing from it. */}
      {scanOptions.length > 1 && (
        <FilterSelect
          label="Scan"
          value={activeScanId}
          onValueChange={onScanIdChange}
          anyValue={ALL_SCANS}
          anyLabel="All scans"
          options={scanOptions.map((option) => ({ value: option.id, label: option.label }))}
          className="max-w-[18rem]"
        />
      )}
      {/* Each level names its bar in the % the rows show, so why a
          row is or is not "Major" reads off the control. */}
      <FilterSelect
        label="Show changes"
        value={level}
        onValueChange={(next) => onLevelChange(toMagnitudeLevel(next))}
        anyValue="all"
        anyLabel="All"
        options={MAGNITUDE_PRESETS.map((preset) => ({
          value: preset.id,
          label: magnitudePresetLabel(preset),
        }))}
      />
    </FilterBar>
  )
}
