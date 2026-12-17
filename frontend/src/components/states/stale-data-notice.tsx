import { RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

/**
 * The inline "refresh failed, showing older data" line for a panel whose
 * background refetch failed while earlier data is still on screen. Use it
 * ABOVE the stale content instead of replacing it with an ErrorState. A first
 * load that fails with nothing to show takes ErrorState instead.
 */
export function StaleDataNotice({
  onRetry,
  retrying = false,
  message = 'Refresh failed. Showing older data.',
  className,
}: {
  onRetry?: () => void
  /** True while the retry is in flight (disables the button). */
  retrying?: boolean
  message?: string
  className?: string
}) {
  return (
    <div
      role="status"
      data-slot="stale-data-notice"
      className={cn(
        'flex flex-wrap items-center gap-x-2 gap-y-1 rounded-card border border-warning/40 bg-warning-soft px-3 py-2 text-body-sm text-fg-secondary',
        className,
      )}
    >
      <span className="min-w-0 flex-1">{message}</span>
      {onRetry && (
        <Button type="button" variant="ghost" size="xs" onClick={onRetry} disabled={retrying}>
          <RefreshCw aria-hidden="true" />
          Retry
        </Button>
      )}
    </div>
  )
}
