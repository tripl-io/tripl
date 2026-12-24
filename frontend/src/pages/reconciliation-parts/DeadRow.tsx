import { Link } from 'react-router-dom'
import type { DeadEvent } from '@/api/reconciliation'
import { Chip } from '@/components/primitives/chip'
import { Dot } from '@/components/primitives/dot'
import { EventName } from '@/components/event-name'
import { Checkbox } from '@/components/ui/checkbox'
import { formatRelativeTime } from '@/lib/datetime'
import { eventNameLabel } from '@/lib/eventName'
import { getMonitoringPath } from '@/lib/monitoring'

export function DeadRow({
  item,
  slug,
  selected,
  onToggle,
  showType,
}: {
  item: DeadEvent
  showType: boolean
  slug: string | undefined
  selected: boolean
  /** Omitted for a viewer: selecting is only ever for Archive. */
  onToggle?: (id: string) => void
}) {
  const isNever = !item.last_seen_at
  return (
    <div
      className="flex min-h-(--row-h) items-center gap-2.5 border-t px-4 py-2 border-border-subtle"
    >
      {onToggle && (
        <Checkbox
          checked={selected}
          onCheckedChange={() => onToggle(item.event_id)}
          aria-label={`Select ${eventNameLabel(item.name)}`}
        />
      )}
      <Dot tone="neutral" size={6} />
      <Link
        to={slug ? getMonitoringPath(slug, { scope_type: 'event', scope_ref: item.event_id }) : '#'}
        className="min-w-0 flex-1 truncate text-body-sm hover:underline text-fg-secondary"
        title={eventNameLabel(item.name)}
      >
        <EventName name={item.name} />
      </Link>
      {showType && item.event_type_name && (
        <Chip variant="outline" size="xs">{item.event_type_name}</Chip>
      )}
      <span className={`tnum shrink-0 text-micro ${isNever ? 'text-warning' : 'text-fg-faint'}`}>
        {formatRelativeTime(item.last_seen_at)}
      </span>
    </div>
  )
}
