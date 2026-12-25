import { Link } from 'react-router-dom'
import { Database } from 'lucide-react'
import { isDemoSource } from '@/components/onboarding-utils'
import { Chip } from '@/components/primitives/chip'
import { FreshnessChip } from '@/components/source-freshness/freshness-chip'
import { DemoSourceBadge } from '@/demo/capabilityBadges'
import { formatDateTime, formatRelativeTime } from '@/lib/datetime'
import { settingsPath } from '@/lib/navigation'
import { dbTypeLabel, type DataSource, type SourceFreshnessItem } from '@/types'
import { sourceHealth } from './overviewHelpers'

export function SourceRow({
  source,
  freshness,
}: {
  source: DataSource
  /** The worst-freshness scan reading this source, if any (F16, #269). */
  freshness?: SourceFreshnessItem | null
}) {
  const { tone, label } = sourceHealth(source)
  const checkedLabel = source.last_test_at
    ? `checked ${formatRelativeTime(source.last_test_at)}`
    : 'never checked'
  const checkedTitle = source.last_test_at
    ? `Last checked ${formatDateTime(source.last_test_at)}`
    : 'Never checked'
  // Wraps on a phone. The fixed columns and chips used to take the whole row,
  // leaving the source name ~40px and slicing "checked 1h" off the edge; now
  // the name keeps an 8rem basis, the engine (the badge already says
  // "synthetic") drops below `sm`, and the check time moves to a second line.
  //
  // The engine shows only when it adds something: a demo source's badge
  // already names it ("Demo warehouse", or "Synthetic" for an older demo), and
  // printing the type beside it said it twice. Same when the source is simply
  // named after its engine ("ClickHouse" beside "ClickHouse").
  // It is the warehouse's name ("ClickHouse"), as the Data sources page writes
  // it, not the raw type key.
  // The status is a toned chip, the one status idiom, rather than grey text
  // next to a coloured dot; the row opens the source.
  const showEngine =
    !isDemoSource(source) &&
    dbTypeLabel(source.db_type).toLowerCase() !== source.name.trim().toLowerCase()
  return (
    <Link
      to={settingsPath(`/settings/data-sources/${source.id}`)}
      className="flex min-h-(--row-h) flex-wrap items-center gap-x-2 gap-y-0.5 py-2 no-underline transition-colors hover:bg-[var(--surface-hover)] text-inherit"
    >
      <Database aria-hidden="true" className="h-3.5 w-3.5 shrink-0 text-fg-tertiary" />
      <span className="min-w-0 flex-1 basis-32 truncate text-body-sm font-medium" title={source.name}>
        {source.name}
      </span>
      {isDemoSource(source) && <DemoSourceBadge source={source} />}
      {showEngine && (
        <span className="hidden shrink-0 text-micro sm:inline text-fg-tertiary">
          {dbTypeLabel(source.db_type)}
        </span>
      )}
      <Chip tone={tone} className="shrink-0">
        {label}
      </Chip>
      {freshness && (
        <FreshnessChip freshness={freshness.freshness} name={freshness.name} size="sm" className="shrink-0" />
      )}
      <span
        className="ml-auto shrink-0 truncate text-right text-caption sm:ml-0 sm:w-[104px] text-fg-tertiary"
        title={checkedTitle}
      >
        {checkedLabel}
      </span>
    </Link>
  )
}
