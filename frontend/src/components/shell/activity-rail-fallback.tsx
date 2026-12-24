import { RefreshCw, RotateCw, X } from 'lucide-react'
import { Button } from '@/components/ui/button'

/**
 * What the activity rail shows when its chunk or feed fails. `onRetry` is left
 * out for a failed chunk: React keeps a rejected lazy import, so only a reload
 * helps there.
 */
export function ActivityRailFallback({
  onClose,
  onRetry,
}: {
  onClose?: () => void
  onRetry?: () => void
}) {
  return (
    <aside
      aria-label="Activity"
      className="flex h-full w-[304px] shrink-0 flex-col items-start gap-3 border-l border-border-subtle bg-bg-sunken p-4"
    >
      <p role="alert" className="text-body text-fg-secondary">
        Activity could not be shown.
      </p>
      <div className="flex flex-wrap gap-2">
        {onRetry && (
          <Button type="button" variant="outline" size="sm" onClick={onRetry}>
            <RefreshCw aria-hidden="true" />
            Try again
          </Button>
        )}
        <Button type="button" variant="outline" size="sm" onClick={() => window.location.reload()}>
          <RotateCw aria-hidden="true" />
          Reload page
        </Button>
        {onClose && (
          <Button type="button" variant="ghost" size="sm" onClick={onClose}>
            <X aria-hidden="true" />
            Close
          </Button>
        )}
      </div>
    </aside>
  )
}
