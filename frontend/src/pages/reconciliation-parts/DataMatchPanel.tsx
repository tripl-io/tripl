import type { CoverageResponse } from '@/api/reconciliation'
import { ErrorState } from '@/components/error-state'
import { InfoTip } from '@/components/info-tip'
import { Chip } from '@/components/primitives/chip'
import { Panel } from '@/components/settings/kit'
import { SectionSkeleton } from '@/components/states'
import { formatNumber } from '@/lib/format'
import { CoverageStrip } from './CoverageStrip'
import {
  COVERAGE_DAYS,
  DATA_MATCH_HELP,
  formatMatchPct,
} from './reconciliationHelpers'

export function DataMatchPanel({
  coverage,
  isError,
  error,
  isLoading,
  onRetry,
}: {
  coverage: CoverageResponse | undefined
  isError: boolean
  error: unknown
  isLoading: boolean
  onRetry: () => void
}) {
  return (
    /* Data match — share of tracked occurrences that matched a planned event (distinct from plan coverage) */
    /* The window is a static label on the panel it describes, not a disabled
        button that read as a greyed-out date picker. Dead events
        runs on the shared DEAD_EVENT_DAYS window and names it itself, so a
        page-level "Last 14 days" would misdescribe that panel. */
    <Panel
      title="Data match"
      right={<Chip size="xs">Last {COVERAGE_DAYS} days</Chip>}
      subtitle={
        coverage
          ? `${formatNumber(coverage.summary.matched_count)} of ${formatNumber(coverage.summary.total_count)} tracked event occurrences matched a planned event`
          : undefined
      }
    >
      {isError && (
        <div className="p-4">
          <ErrorState
            title="Data match unavailable"
            error={error}
            onRetry={onRetry}
            compact
          />
        </div>
      )}
      {isLoading && (
        <SectionSkeleton variant="rows" rows={2} label="Loading data match…" />
      )}
      {coverage && (
        <div className="flex items-center gap-6 p-4">
          <div className="flex min-w-[120px] flex-col gap-0.5">
            {/* The hero figure: the display step of the type scale,
                sans with tabular digits rather than mono. */}
            {/* No occurrences is not a result: a neutral "—", not a big
                accent "0%". */}
            <span
              className={`tnum text-display font-semibold leading-none ${
                coverage.summary.total_count > 0 ? 'text-accent' : 'text-fg-faint'
              }`}
            >
              {coverage.summary.total_count > 0 ? formatMatchPct(coverage.summary) : '—'}
            </span>
            <span className="inline-flex items-center gap-1 text-caption text-fg-tertiary">
              occurrences matched
              <InfoTip help={DATA_MATCH_HELP} label="About matched occurrences" />
            </span>
          </div>
          <CoverageStrip items={coverage.items} days={coverage.days} />
        </div>
      )}
    </Panel>
  )
}
