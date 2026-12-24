import { Button } from '@/components/ui/button'
import { formatNumber } from '@/lib/format'

/** "Showing X of Y" and, while rows are hidden, "Show N more". Same in both panels. */
export function ListFooter({
  shown,
  total,
  pageSize,
  onMore,
  loading = false,
  disabled = false,
}: {
  shown: number
  total: number
  pageSize: number
  onMore: () => void
  loading?: boolean
  disabled?: boolean
}) {
  if (shown >= total) return null
  return (
    <div className="flex flex-wrap items-center gap-2.5 border-t px-4 py-2 text-caption border-border-subtle text-fg-tertiary">
      <span>
        Showing {formatNumber(shown)} of {formatNumber(total)}
      </span>
      <Button size="xs" variant="outline" disabled={disabled} onClick={onMore}>
        {loading ? 'Loading…' : `Show ${formatNumber(Math.min(total - shown, pageSize))} more`}
      </Button>
    </div>
  )
}
