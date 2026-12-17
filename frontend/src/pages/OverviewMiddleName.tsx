import { cn } from '@/lib/utils'

const TAIL_CHARS = 12
const SPLIT_FROM = 28

/**
 * An event name that gives up its middle, not its end, when the row is too
 * narrow. Names share long prefixes and differ in the suffix
 * (`page_trial_post_paywall_…_chosen`), so an end ellipsis shows a list of
 * identical-looking rows. The full text stays in a screen-reader-only span and
 * the title, so the split halves are presentation only.
 */
export function MiddleTruncatedName({ name, className }: { name: string; className?: string }) {
  if (name.length <= SPLIT_FROM) {
    return (
      <span className={cn('truncate', className)} title={name}>
        {name}
      </span>
    )
  }
  return (
    <span className={cn('flex min-w-0', className)} title={name}>
      <span className="sr-only">{name}</span>
      <span aria-hidden="true" className="truncate">
        {name.slice(0, -TAIL_CHARS)}
      </span>
      <span aria-hidden="true" className="shrink-0">
        {name.slice(-TAIL_CHARS)}
      </span>
    </span>
  )
}
